"""Tests for the evaluation harness (runtriage.evalset) and its labeled cases.

These check that the labels are well formed and the scorer behaves. They never hard-code
baseline numbers, so improving the rules does not break them.
"""
from __future__ import annotations

import json

import pytest

from runtriage import evalset as E
from runtriage.harness import LLMResponse
from runtriage.models import Confidence, Diagnosis, FailureType

CASES = E.load_cases()
BY_ID = {c["id"]: c for c in CASES}
TAXONOMY = {t.value for t in FailureType}


def make(ftype="missing_column", model="stg_orders", conf=Confidence.HIGH, fix="Add the column", related=None, column=None):
    return Diagnosis(
        failure_type=FailureType(ftype), model=model, column=column, summary="s", evidence=[],
        suggested_fix=fix, confidence=conf, source="rules", related_failures=related or [],
    )


# ---------------------------------------------------------------- the labeled set
def test_cases_load_and_are_unique():
    assert len(CASES) >= 40
    assert len({c["id"] for c in CASES}) == len(CASES)
    assert {c["source"] for c in CASES} == {"dagster", "airflow", "dbt"}


def test_set_covers_the_hard_kinds():
    tags = {t for c in CASES for t in c.get("tags", [])}
    assert {"ambiguous", "multi_failure", "misleading_token", "no_failure", "cascade"} <= tags


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_case_labels_are_well_formed(case):
    assert case.get("difficulty") in {"easy", "medium", "hard"}
    assert case.get("realism") in {"observed", "modelled"}
    roots = case["expected"]["roots"]
    if "no_failure" in case.get("tags", []) or roots == [] and case["expected"].get("unreadable"):
        assert roots == []
        return
    assert roots
    for root in roots:
        assert root["failure_type"] in TAXONOMY or root["failure_type"] in {"code_error", "disk_full", "source_data_new_values"}
        for t in E.as_list(root.get("accept_types")):
            assert t in TAXONOMY
        for c in E.as_list(root["confidence"]):
            assert c in E.LEVELS
        for t in E.as_list(root.get("must_not_be")):
            assert t in TAXONOMY
    if case["source"] == "dbt":
        for name in case["dbt"].get("failed") or {}:
            assert name in E.DBT_GRAPH
    else:
        graph = case["graph"]
        for step, ups in graph.items():
            assert all(u in graph for u in ups), f"{case['id']}: unknown upstream of {step}"
        for step in case.get("failed") or {}:
            assert step in graph
        for root in roots:
            for step in [root.get("origin"), *E.as_list(root.get("observed_at"))]:
                assert step is None or step in graph


@pytest.mark.parametrize("case", [c for c in CASES if c["source"] != "dbt" and c.get("expected", {}).get("roots")], ids=lambda c: c["id"])
def test_declared_downstream_matches_graph_search(case):
    """Hand-written downstream labels must agree with an independent graph search."""
    _, failed, skipped = E.build_record(case)
    roots = case["expected"]["roots"]
    for root in roots:
        declared = root.get("downstream")
        if declared in (None, "auto"):
            continue
        observed = E.as_list(root.get("observed_at")) or [root["origin"]]
        reach = E._descendants(observed[0], case["graph"]) & (failed | skipped)
        others = {r.get("origin") for r in roots if r is not root}
        assert set(declared) == reach - others - set(observed), case["id"]


# ---------------------------------------------------------------- the scorer
ROOT = {"origin": "stg_orders", "failure_type": "missing_column", "confidence": "high"}


def test_verdicts():
    assert E.verdict(make(), ROOT) == "correct"
    assert E.verdict(make(model="orders"), {**ROOT, "observed_at": "orders"}) == "right_symptom"
    assert E.verdict(make("type_mismatch"), ROOT) == "wrong"
    assert E.verdict(make("unknown", conf=Confidence.LOW), ROOT) == "abstain"
    assert E.verdict(make("test_failure", conf=Confidence.LOW), ROOT) == "abstain"
    assert E.verdict(make("unknown", conf=Confidence.LOW), {**ROOT, "failure_type": "unknown"}) == "correct"
    assert E.verdict(make("timeout"), {**ROOT, "failure_type": "unknown"}) == "wrong"
    assert E.verdict(make("bad_payload"), {**ROOT, "accept_types": ["bad_payload"]}) == "correct"


def test_confidence_relation():
    assert E.conf_relation("high", "medium") == "over"
    assert E.conf_relation("low", "medium") == "under"
    assert E.conf_relation("medium", ["medium", "high"]) == "ok"
    assert E.conf_relation("high", ["medium", "high"]) == "ok"


def test_fix_only_counts_when_shown():
    assert E.fix_shown(make())
    assert not E.fix_shown(make(conf=Confidence.MEDIUM))
    assert not E.fix_shown(make(fix=None))


def test_matching_ignores_unlabeled_locations():
    case = {"id": "x", "source": "airflow", "graph": {"a": [], "b": ["a"]},
            "expected": {"roots": [{**ROOT, "origin": "a", "downstream": ["b"]}]}}
    res = E.score_case(case, [make(model="zzz")], {"a"}, {"b"})
    assert res["spurious"] == 1 and res["roots"][0]["best_verdict"] == "missed"
    assert not res["grouping_exact"]


def test_hidden_root_is_detected():
    case = {"id": "x", "source": "airflow", "graph": {"a": [], "b": ["a"]},
            "expected": {"roots": [{**ROOT, "origin": "a"}, {**ROOT, "origin": "b"}]}}
    res = E.score_case(case, [make(model="a", related=["b"])], {"a", "b"}, set())
    assert [r["best_verdict"] for r in res["roots"]] == ["correct", "missed"]
    assert res["roots"][1]["hidden_by_grouping"]


def test_summary_false_confident_rate():
    case = {"id": "x", "source": "airflow", "graph": {"a": []}, "difficulty": "easy", "tags": [],
            "expected": {"roots": [{**ROOT, "origin": "a", "failure_type": "timeout"}]}}
    wrong = E.score_case(case, [make(model="a")], {"a"}, set())
    right = E.score_case(case, [make("timeout", model="a")], {"a"}, set())
    s = E.summarize([wrong, right])
    assert s["false_confident"]["false_confident_rate"] == 0.5
    assert s["root_cause"]["strict_accuracy"] == 0.5


def test_negative_case_with_diagnosis_is_a_false_positive():
    case = {"id": "n", "source": "airflow", "graph": {"a": []}, "tags": ["no_failure"], "expected": {"roots": []}}
    s = E.summarize([E.score_case(case, [make(model="a")], set(), set())])
    assert s["false_positives"]["cases_with_a_diagnosis"] == 1


# ---------------------------------------------------------------- running it
def test_runs_offline_end_to_end(tmp_path):
    results = [E.run_case(c) for c in CASES]
    assert len(results) == len(CASES)
    assert all(r["cost_usd"] == 0 for r in results)
    summary = E.summarize(results)
    assert summary["cases"] == len(CASES)
    assert summary["false_positives"]["cases_with_a_diagnosis"] == 0  # healthy runs stay quiet
    md = E.render_markdown(results, summary, "test")
    assert "False-confident rate" in md
    out = tmp_path / "r.json"
    assert E.main(["--json", str(out), "--md", str(tmp_path / "r.md")]) == 0
    assert json.loads(out.read_text())["summary"]["cases"] == len(CASES)


def test_runs_are_deterministic():
    a = [E.run_case(BY_ID[i])["items"] for i in ("db_renamed_column", "dg_rate_limit")]
    b = [E.run_case(BY_ID[i])["items"] for i in ("db_renamed_column", "dg_rate_limit")]
    assert a == b


def test_paid_run_is_refused_without_confirmation(capsys):
    from runtriage import providers

    class Dummy:
        pass

    orig = providers.make_provider
    providers.make_provider = lambda spec: Dummy()
    try:
        assert E.main(["--agent", "--model", "groq:x", "--only", "dg_zero"]) == 2
    finally:
        providers.make_provider = orig
    assert "--yes-paid" in capsys.readouterr().err


class Scripted:
    def __init__(self):
        self.calls = 0

    def complete(self, messages, tools):
        self.calls += 1
        return LLMResponse(
            text='{"failure_type": "bad_payload", "model": "orders_mart", "column": null, "summary": "s", '
                 '"evidence": ["e"], "suggested_fix": "f", "confidence": "medium"}',
            tool_calls=[], input_tokens=10, output_tokens=10, cost_usd=0.001)


def test_agent_path_with_scripted_provider():
    provider = Scripted()
    res = E.run_case(BY_ID["dg_zero_division"], provider)
    assert res["escalated"] == 1
    assert provider.calls >= 1
    assert res["cost_usd"] > 0
    assert res["items"][0]["source"] == "agent"
