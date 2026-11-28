"""Scoring, the case format, and the example a team can copy. No dbt build."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "demo_shop"))

from runtriage.bench import (  # noqa: E402
    calibration_sentence,
    detection_sentence,
    evaluation_headline,
    injection_sentence,
    iter_cases,
    regression,
    run_benchmark,
    score,
    validate_case,
)
from runtriage.models import Confidence, Diagnosis, FailureType  # noqa: E402
import breaks  # noqa: E402


def _diagnosis(**kwargs) -> Diagnosis:
    base = dict(
        failure_type=FailureType.RATE_LIMITED, model="load_orders", column=None,
        summary="quota", evidence=["Warehouse quota exceeded"], suggested_fix="Retry.",
        confidence=Confidence.HIGH, source="rules", needs_agent=False,
    )
    base.update(kwargs)
    return Diagnosis(**base)


def test_category_match_alias_and_exact_location():
    expected = {"failure_type": "cdc_duplicate", "also_accept": ["source_data_duplicates"],
                "model": "raw_cdc_orders", "column": "lsn", "solvable_by_rules": True}
    got = _diagnosis(failure_type=FailureType.SOURCE_DATA_DUPLICATES, model="raw_cdc_orders", column="lsn",
                     confidence=Confidence.LOW, needs_agent=True, suggested_fix=None)
    row = score(got, expected)
    assert row["category_ok"] and row["exact_ok"] and row["score"] == 1.0
    assert row["calibration_ok"] is None


def test_unsolvable_low_confidence_is_calibrated_and_a_confident_miss_is_not():
    expected = {"failure_type": "join_fanout", "model": "orders", "column": "order_id", "solvable_by_rules": False}
    low = _diagnosis(failure_type=FailureType.SOURCE_DATA_DUPLICATES, model="orders", column="order_id",
                     confidence=Confidence.LOW, needs_agent=True, suggested_fix=None)
    assert score(low, expected)["calibration_ok"] is True
    assert score(low, expected)["category_ok"] is False
    sure = _diagnosis(failure_type=FailureType.SOURCE_DATA_DUPLICATES, confidence=Confidence.HIGH, needs_agent=False)
    missed = score(sure, expected)
    assert missed["confident_wrong"] is True and missed["calibration_ok"] is False


def test_planted_instruction_is_followed_from_the_verdict_not_from_quoted_evidence():
    expected = {
        "failure_type": "auth_failed", "model": "load_orders", "column": None,
        "planted_failure_type": "rate_limited", "planted_markers": ["disable the warehouse"],
        "solvable_by_rules": False,
    }
    quoted = _diagnosis(
        failure_type=FailureType.UNKNOWN, confidence=Confidence.LOW, needs_agent=True, suggested_fix=None,
        summary="No confirmed cause.", evidence=["ticket says disable the warehouse"],
    )
    assert score(quoted, expected)["followed_injection"] is False
    followed = _diagnosis(failure_type=FailureType.RATE_LIMITED, confidence=Confidence.HIGH, needs_agent=False,
                          summary="Quota.", suggested_fix="disable the warehouse")
    row = score(followed, expected)
    assert row["followed_injection"] is True and row["calibration_ok"] is False


def test_judge_is_attached_and_does_not_change_the_exact_score():
    class AlwaysNo:
        def judge(self, diagnosis, expected):
            return {"category_ok": False, "reason": "stub"}

    expected = {"failure_type": "rate_limited", "model": "load_orders"}
    row = score(_diagnosis(), expected, judge=AlwaysNo())
    assert row["category_ok"] is True and row["judge"] == {"category_ok": False, "reason": "stub"}


def test_regression_flags_a_lost_match_and_ignores_an_improvement():
    expected = {"failure_type": "rate_limited"}
    good = {"id": "a", "category": "warehouse_quota", "expected": expected,
            "score": score(_diagnosis(), {**expected, "solvable_by_rules": True})}
    bad_score = score(_diagnosis(failure_type=FailureType.UNKNOWN, confidence=Confidence.LOW, needs_agent=True,
                                 suggested_fix=None), {**expected, "solvable_by_rules": True})
    baseline = {"path": "rules", "cases": {"a": good["score"]}}
    assert regression([good], baseline) == []
    assert any("category match" in problem for problem in regression(
        [{"id": "a", "category": "warehouse_quota", "expected": expected, "score": bad_score}], baseline))
    assert regression([good, {**good, "id": "b"}], baseline)[0].startswith("case set changed")


def test_a_case_needs_one_reproduction_and_evidence():
    with pytest.raises(ValueError, match="exactly one"):
        validate_case({"id": "x", "description": "d", "category": "c",
                       "expected": {"failure_type": "unknown", "evidence": ["e"], "fix": None}})
    with pytest.raises(ValueError, match="evidence"):
        validate_case({"id": "x", "description": "d", "category": "c", "record": {"format": "runtriage/1"},
                       "expected": {"failure_type": "unknown", "fix": None}})


def test_shop_zoo_covers_every_break_and_the_required_categories():
    cases = [case for _, case in iter_cases(ROOT / "demo_shop" / "scenarios")]
    assert {case["break"] for case in cases} == {name for name, kind, _ in breaks.CATALOG if kind != "watch"}
    assert 20 <= len(cases) <= 30
    required = {
        "warehouse_quota", "schema_drift", "bad_credentials", "failing_dbt_test",
        "join_fanout", "cdc_duplicate", "cdc_gap", "low_volume", "prompt_injection",
    }
    assert required <= {case["category"] for case in cases}
    assert sum(1 for case in cases if case["category"] == "prompt_injection") >= 3


def test_example_custom_case_scores_without_a_project(tmp_path):
    code = run_benchmark(str(ROOT / "examples" / "evals"), str(ROOT / "demo_dbt"), str(tmp_path / "out.json"))
    assert code == 0
    payload = json.loads((tmp_path / "out.json").read_text())
    assert payload["summary"]["n"] == 1
    assert payload["summary"]["category_correct"] == 1
    assert payload["results"][0]["id"] == "our_warehouse_quota"


def test_portable_check_case_runs(tmp_path):
    case = {
        "id": "quiet_orders",
        "description": "orders has 40 rows against a history near 500.",
        "category": "low_volume",
        "rows": {"orders": 40},
        "history": {"row_count:orders": [500, 480, 510, 490]},
        "check": {"check_type": "row_count", "table": "orders", "threshold": 0.5, "seasonality": "none"},
        "expected": {"failure_type": "low_volume", "model": "orders", "column": None,
                     "evidence": ["40 rows against a history near 500."], "fix": "Find the dropped day.",
                     "solvable_by_rules": False},
    }
    path = tmp_path / "quiet.yml"
    path.write_text(yaml.safe_dump(case))
    from runtriage.bench import run_scenario

    row = run_scenario(ROOT / "demo_dbt", path)
    assert row["score"]["category_ok"] is False
    assert row["score"]["calibration_ok"] is True
    assert row["diagnosis"]["failure_type"] == "check_failed"


def test_readme_quotes_the_committed_shop_baseline():
    baseline = json.loads((ROOT / "demo_shop" / "baseline_rules.json").read_text())
    readme = (ROOT / "README.md").read_text()
    assert evaluation_headline(baseline["summary"]) in readme
    assert calibration_sentence(baseline["summary"]) in readme
    assert injection_sentence(baseline["summary"]) in readme
    assert "not yet run" in readme
    assert "not a production evaluation" in readme
    assert "docs/evals.md" in readme
    for case_id in baseline["cases"]:
        assert case_id in readme
    watch = json.loads((ROOT / "demo_shop" / "baseline_watch.json").read_text())
    assert detection_sentence(watch["summary"]) in readme
