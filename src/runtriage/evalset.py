"""Evaluation harness: labeled failure scenarios, scored against what runtriage reports.

    python -m runtriage.evalset                       # offline, rules layer only, free
    python -m runtriage.evalset --json out.json --md out.md -v
    python -m runtriage.evalset --agent --model groq:llama-3.3-70b-versatile --yes-paid --max-usd 0.50

Cases live in scenarios/eval/*.yml (see the README there). Each case builds a run record
(Dagster, Airflow) or a set of dbt artifacts, runs the real adapters and the rules layer,
and compares every diagnosis with the labeled root causes.

Metrics: root-cause accuracy, grouping, confidence calibration, false-confident rate,
false positives, fix usefulness, report clarity and cost. See docs/EVAL.md.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

from . import report, rules
from .adapters.dbt import collect
from .adapters.record import FORMAT, context_from_record
from .models import Confidence, Diagnosis, FailureType, RunContext

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CASES = ROOT / "scenarios" / "eval"
LEVELS = {"low": 0, "medium": 1, "high": 2}
ABSTAIN_TYPES = {FailureType.UNKNOWN.value, FailureType.TEST_FAILURE.value}
NOMINAL = {"high": 0.9, "medium": 0.6, "low": 0.3}  # assumption used only for the calibration error
TAXONOMY = {t.value for t in FailureType}
AGENT_CAP_USD = 0.25  # Budget.max_cost_usd default


# ---------------------------------------------------------------- loading
def load_cases(directory: str | Path = DEFAULT_CASES) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for path in sorted(Path(directory).glob("*.yml")):
        doc = yaml.safe_load(path.read_text()) or {}
        dags = doc.get("dags", {})
        for case in doc.get("cases", []):
            case = dict(case)
            case["file"] = path.name
            if case.get("dag"):
                case["graph"] = dags[case["dag"]]
            cases.append(case)
    ids = [c["id"] for c in cases]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f"Duplicate case ids: {sorted(dupes)}")
    return cases


def as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def short(step_id: str) -> str:
    return step_id.split(".")[2] if step_id.count(".") >= 2 else step_id


# ---------------------------------------------------------------- generic graphs
def _descendants(node: str, parents: dict[str, list[str]]) -> set[str]:
    kids: dict[str, list[str]] = defaultdict(list)
    for child, ups in parents.items():
        for up in ups:
            kids[up].append(child)
    seen: set[str] = set()
    stack = list(kids.get(node, []))
    while stack:
        n = stack.pop()
        if n not in seen:
            seen.add(n)
            stack.extend(kids.get(n, []))
    return seen


# ---------------------------------------------------------------- dagster / airflow fixtures
def build_record(case: dict[str, Any]) -> tuple[dict[str, Any], set[str], set[str]]:
    """A run record from a dag and the failed steps. Returns (record, failed, skipped)."""
    graph: dict[str, list[str]] = case["graph"]
    failed_spec: dict[str, dict[str, Any]] = case.get("failed") or {}
    failed = set(failed_spec)
    skipped: set[str] = set()
    for step in failed:
        skipped |= _descendants(step, graph)
    skipped -= failed
    override = case.get("status") or {}
    kind = "asset" if case["source"] == "dagster" else "task"
    steps = []
    for step_id, upstream in graph.items():
        status = override.get(step_id) or ("failed" if step_id in failed else "skipped" if step_id in skipped else "success")
        entry: dict[str, Any] = {"id": step_id, "kind": kind, "status": status, "upstream": list(upstream), "checks": None}
        spec = failed_spec.get(step_id)
        if spec:
            if spec.get("etype"):
                entry["error_type"] = spec["etype"]
            entry["error"] = spec.get("err", "")
            if spec.get("loc"):
                entry["location"] = spec["loc"]
        steps.append(entry)
    record = {"format": FORMAT, "source": case["source"], "run_id": case["id"], "steps": steps}
    return record, failed, {s["id"] for s in steps if s["status"] == "skipped"}


# ---------------------------------------------------------------- dbt fixtures (graph of demo_dbt)
def _dbt_graph() -> dict[str, dict[str, Any]]:
    g: dict[str, dict[str, Any]] = {}
    for seed in ("raw_customers", "raw_orders", "raw_payments"):
        g[seed] = {"type": "seed", "deps": []}
    g["stg_customers"] = {"type": "model", "deps": ["raw_customers"], "path": "models/staging/stg_customers.sql"}
    g["stg_orders"] = {"type": "model", "deps": ["raw_orders"], "path": "models/staging/stg_orders.sql"}
    g["stg_payments"] = {"type": "model", "deps": ["raw_payments"], "path": "models/staging/stg_payments.sql"}
    g["orders"] = {"type": "model", "deps": ["stg_orders", "stg_payments"], "path": "models/marts/orders.sql"}
    g["customers"] = {"type": "model", "deps": ["stg_customers", "orders"], "path": "models/marts/customers.sql"}
    generic = [
        ("unique", "stg_customers", "customer_id"), ("not_null", "stg_customers", "customer_id"),
        ("unique", "stg_orders", "order_id"), ("not_null", "stg_orders", "order_id"),
        ("not_null", "stg_orders", "customer_id"),
        ("accepted_values", "stg_orders", "status"),
        ("unique", "stg_payments", "payment_id"), ("not_null", "stg_payments", "payment_id"),
        ("unique", "orders", "order_id"), ("not_null", "orders", "order_id"),
        ("unique", "customers", "customer_id"), ("not_null", "customers", "customer_id"),
    ]
    for test, model, column in generic:
        name = f"{test}_{model}_{column}"
        if test == "accepted_values":
            name += "__placed__shipped__completed__returned"
        g[name] = {"type": "test", "deps": [model], "attached": model, "test": test, "column": column,
                   "path": "models/schema.yml"}
    g["assert_no_orders_dropped"] = {"type": "test", "deps": ["raw_orders", "stg_orders"], "attached": None,
                                     "test": None, "column": None, "path": "tests/assert_no_orders_dropped.sql"}
    return g


DBT_GRAPH = _dbt_graph()
DBT_PARENTS = {n: spec["deps"] for n, spec in DBT_GRAPH.items()}


def _uid(name: str) -> str:
    spec = DBT_GRAPH[name]
    if spec["type"] == "test":
        return f"test.shop.{name}.{hashlib.md5(name.encode()).hexdigest()[:10]}"
    return f"{spec['type']}.shop.{name}"


def dbt_skipped(failed: dict[str, dict[str, Any]], mode: str) -> set[str]:
    """What dbt build skips: everything downstream of an error or a failing test."""
    if mode == "test":
        return set()
    skipped: set[str] = set()
    for name, spec in failed.items():
        if spec.get("status") not in ("error", "fail"):
            continue
        g = DBT_GRAPH[name]
        if g["type"] == "test":
            model = g.get("attached")
            if model:  # sibling tests of the same model still run
                own_tests = {n for n, s in DBT_GRAPH.items() if s["type"] == "test" and s.get("attached") == model}
                skipped |= _descendants(model, DBT_PARENTS) - own_tests
        else:  # a failed model or seed skips everything below it, its own tests included
            skipped |= _descendants(name, DBT_PARENTS)
    return skipped - set(failed)


def build_dbt_context(case: dict[str, Any], workdir: Path) -> tuple[RunContext, set[str], set[str]]:
    spec = case["dbt"]
    failed_spec: dict[str, dict[str, Any]] = spec.get("failed") or {}
    for name in failed_spec:
        if name not in DBT_GRAPH:
            raise ValueError(f"{case['id']}: unknown dbt node {name!r}")
    skipped = dbt_skipped(failed_spec, spec.get("mode", "build"))
    (workdir / "target").mkdir(parents=True)
    (workdir / "logs").mkdir()

    nodes = {}
    for name, g in DBT_GRAPH.items():
        node: dict[str, Any] = {
            "name": name, "resource_type": g["type"], "original_file_path": g.get("path", f"seeds/{name}.csv"),
            "depends_on": {"nodes": [_uid(d) for d in g["deps"]]},
        }
        if g["type"] == "test":
            node["attached_node"] = _uid(g["attached"]) if g.get("attached") else None
            node["column_name"] = g.get("column")
            if g.get("test"):
                node["test_metadata"] = {"name": g["test"]}
        nodes[_uid(name)] = node
    if spec.get("manifest") != "missing":
        (workdir / "target" / "manifest.json").write_text(json.dumps({"nodes": nodes}))

    results = []
    for name, g in DBT_GRAPH.items():
        if name in failed_spec:
            f = failed_spec[name]
            results.append({"unique_id": _uid(name), "status": f["status"], "message": f.get("message", ""),
                            "failures": f.get("failures")})
        elif name in skipped:
            results.append({"unique_id": _uid(name), "status": "skipped", "message": None, "failures": None})
        else:
            results.append({"unique_id": _uid(name), "status": "pass" if g["type"] == "test" else "success",
                            "message": None, "failures": None})
    if spec.get("malformed_entry"):  # a result without unique_id, as a cut-off or hand-edited file can have
        results.insert(1, {"status": "error", "message": "boom", "failures": None})
    log_lines = ["Running with dbt=1.9.3"] + [
        line for f in failed_spec.values() for line in (f.get("message") or "").splitlines()]
    if spec.get("parse_error"):
        log_lines += spec["parse_error"].splitlines()
    log_path = workdir / "logs" / "dbt.log"
    log_path.write_text("\n".join(log_lines))
    if not spec.get("parse_error") or spec.get("stale"):
        rr = workdir / "target" / "run_results.json"
        text = json.dumps({"metadata": {"invocation_id": case["id"]}, "results": results})
        damage = spec.get("input")  # truncated: cut mid-file; empty: zero bytes; missing: no file at all
        if damage == "truncated":
            text = text[: len(text) // 2]
        elif damage == "empty":
            text = ""
        if damage != "missing":
            rr.write_text(text)
        if spec.get("stale"):
            old = time.time() - 24 * 3600
            os.utime(rr, (old, old))
    return collect(workdir), set(failed_spec), skipped


# ---------------------------------------------------------------- expected downstream
def expected_downstream(case: dict[str, Any], root: dict[str, Any], failed: set[str], skipped: set[str]) -> list[str]:
    """Steps a root explains: descendants of where it surfaced that failed or were skipped.

    Computed by plain graph search over the fixture, independently of runtriage's own lineage code."""
    declared = root.get("downstream")
    if declared not in (None, "auto"):
        return list(declared)
    if declared is None and case["source"] != "dbt":
        return []
    observed = as_list(root.get("observed_at"))
    basis = observed[0] if len(observed) == 1 else root.get("origin")
    if case["source"] == "dbt":
        if case["dbt"].get("parse_error") and not case["dbt"].get("failed"):
            return []
        parents, graph_nodes = DBT_PARENTS, DBT_GRAPH
    else:
        parents, graph_nodes = case["graph"], {}
    if not basis or basis not in parents:
        return []
    desc = _descendants(basis, parents)
    excluded = set(observed)
    if case["source"] == "dbt":  # tests attached to the same model are peers, not consequences
        excluded |= {n for n, s in graph_nodes.items() if s["type"] == "test" and s.get("attached") == basis}
    if case["source"] == "dbt":  # the label counts models and seeds, not their tests
        failed, skipped = ({n for n in failed if graph_nodes[n]["type"] != "test"},
                           {n for n in skipped if graph_nodes[n]["type"] != "test"})
    other_roots = set()
    for r in case["expected"]["roots"]:
        if r is not root:
            other_roots |= set(as_list(r.get("observed_at"))) | ({r["origin"]} if r.get("origin") else set())
    return sorted((desc & (failed | skipped)) - excluded - other_roots)


# ---------------------------------------------------------------- matching and scoring
def root_locations(root: dict[str, Any]) -> set[str | None]:
    return {root.get("origin")} | set(as_list(root.get("observed_at")))


def match(diagnoses: list[Diagnosis], roots: list[dict[str, Any]]) -> dict[int, int | None]:
    """Assign each diagnosis to the labeled root whose location it names, or None."""
    out: dict[int, int | None] = {}
    for i, d in enumerate(diagnoses):
        hits = [j for j, r in enumerate(roots) if d.model in root_locations(r)]
        out[i] = hits[0] if hits else None
    return out


def verdict(d: Diagnosis, root: dict[str, Any]) -> str:
    """correct | right_symptom | abstain | wrong."""
    expected = root["failure_type"]
    ok_types = {expected, *as_list(root.get("accept_types"))}
    ftype = d.failure_type.value
    if ftype in ABSTAIN_TYPES:
        return "correct" if expected == FailureType.UNKNOWN.value else "abstain"
    if expected == FailureType.UNKNOWN.value or ftype not in ok_types:
        return "wrong"
    if d.model == root.get("origin"):
        return "correct"
    return "right_symptom"


RANK = {"correct": 3, "right_symptom": 2, "abstain": 1, "wrong": 0}


def fix_shown(d: Diagnosis) -> bool:
    return d.confidence == Confidence.HIGH and bool(d.suggested_fix)


def conf_relation(predicted: str, expected: Any) -> str:
    levels = [LEVELS[c] for c in as_list(expected)]
    p = LEVELS[predicted]
    return "over" if p > max(levels) else "under" if p < min(levels) else "ok"


def score_case(case: dict[str, Any], diagnoses: list[Diagnosis], failed: set[str], skipped: set[str]) -> dict[str, Any]:
    roots = case["expected"]["roots"]
    assignment = match(diagnoses, roots)
    items = []
    for i, d in enumerate(diagnoses):
        j = assignment[i]
        if j is None:
            v, root = "wrong", None
        else:
            root = roots[j]
            v = verdict(d, root)
        rel = None
        fix_hit = None
        col_ok = None
        if root is not None:
            rel = conf_relation(d.confidence.value, root["confidence"])
            if fix_shown(d) and root.get("fix_any"):
                fix_hit = any(k.lower() in (d.suggested_fix or "").lower() for k in root["fix_any"])
            if root.get("column") and v in ("correct", "right_symptom"):
                col_ok = (d.column or "").lower() in [str(c).lower() for c in as_list(root["column"])]
        items.append({
            "index": i, "root": j, "spurious": j is None, "verdict": v,
            "failure_type": d.failure_type.value, "model": d.model, "column": d.column,
            "confidence": d.confidence.value, "source": d.source, "needs_agent": d.needs_agent,
            "confidence_vs_label": rel, "fix_shown": fix_shown(d), "fix_hit": fix_hit, "column_ok": col_ok,
            "cost_usd": d.cost_usd, "steps": d.steps,
            "must_not_be_hit": bool(root and d.failure_type.value in as_list(root.get("must_not_be"))),
        })

    per_root = []
    all_names = {short(x) for x in failed | skipped}
    for j, root in enumerate(roots):
        mine = [it for it in items if it["root"] == j]
        best = max(mine, key=lambda it: RANK[it["verdict"]], default=None)
        want = set(expected_downstream(case, root, failed, skipped))
        hidden = False
        blast = None
        if best is None:
            locs = {x for x in root_locations(root) if x}
            hidden = any(locs & {short(r) for r in d.related_failures} for d in diagnoses)
        else:
            reported_all = {short(r) for r in diagnoses[best["index"]].related_failures}
            tests = {n for n in reported_all if n in DBT_GRAPH and DBT_GRAPH[n]["type"] == "test"}
            reported = reported_all - tests  # test nodes are counted separately
            tp = len(reported & want)
            blast = {"expected": len(want), "reported": len(reported), "precision": tp / len(reported) if reported else 1.0,
                     "recall": tp / len(want) if want else 1.0, "over": sorted(reported - want), "tests_counted": len(tests)}
        per_root.append({
            "origin": root.get("origin"), "failure_type": root["failure_type"], "in_taxonomy": root["failure_type"] in TAXONOMY,
            "best_verdict": best["verdict"] if best else "missed", "reports": len(mine),
            "over_split": max(0, len(mine) - 1), "hidden_by_grouping": hidden, "blast": blast,
        })
    spurious = [it for it in items if it["spurious"]]
    exact = (len(diagnoses) == len(roots) and not spurious and all(
        r["reports"] == 1 and r["best_verdict"] != "missed" for r in per_root))
    clarity = [report.brief_lines(d) for d in diagnoses]
    return {
        "id": case["id"], "source": case["source"], "difficulty": case.get("difficulty"), "tags": case.get("tags", []),
        "expected_roots": len(roots), "reports": len(diagnoses), "grouping_exact": exact,
        "spurious": len(spurious), "items": items, "roots": per_root,
        "visible_words": report.visible_words(diagnoses),
        "max_lines": max((len(c) for c in clarity), default=0),
        "max_line_chars": max((len(line) for c in clarity for line in c), default=0),
        "unknown_location": sum(1 for d in diagnoses if not d.model),
        "text": report.to_text(diagnoses), "names_in_run": len(all_names),
    }


# ---------------------------------------------------------------- running
def build_context(case: dict[str, Any], workdir: Path) -> tuple[RunContext, set[str], set[str]]:
    if case["source"] == "dbt":
        return build_dbt_context(case, workdir)
    record, failed, skipped = build_record(case)
    return context_from_record(record, str(workdir)), failed, skipped


def run_case(case: dict[str, Any], provider: Any = None, verifier: Any = None) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        ctx, failed, skipped = build_context(case, Path(tmp) / "run")
        t0 = time.perf_counter()
        diagnoses = rules.diagnose(ctx)
        rules_ms = (time.perf_counter() - t0) * 1000
        rules_only = diagnoses
        flagged = bool(ctx.run_results_error) or (
            case["source"] == "dbt" and not ctx.parse_error and not (Path(tmp) / "run" / "target" / "run_results.json").exists())
        if provider is not None and any(d.needs_agent for d in diagnoses):
            diagnoses = _escalate(ctx, diagnoses, provider, verifier, Path(tmp) / "trace.jsonl")
    result = score_case(case, diagnoses, failed, skipped)
    result["unreadable_expected"] = bool(case["expected"].get("unreadable"))
    result["unreadable_flagged"] = flagged  # the tool says the run data is unreadable or absent (the CLI exits 2 or 3)
    result["rules_ms"] = round(rules_ms, 3)
    result["escalated"] = sum(1 for d in rules_only if d.needs_agent)
    result["cost_usd"] = round(sum(d.cost_usd for d in diagnoses), 6)
    return result


def _escalate(ctx: RunContext, diagnoses: list[Diagnosis], provider: Any, verifier: Any, trace_path: Path) -> list[Diagnosis]:
    from .eval import apply_verification, verify_diagnosis
    from .guardrails import Budget
    from .harness import Trace, run_agent
    from .knowledge import build_index
    from .tools import Toolbox

    trace = Trace(trace_path)
    index = build_index(ctx.manifest, None)
    out = []
    for d in diagnoses:
        if d.needs_agent:
            d = run_agent(Toolbox(ctx=ctx, index=index, budget=Budget(), no_data=True), provider, trace, hint=d)
            if verifier is not None and d.source == "agent":
                d = apply_verification(d, verify_diagnosis(d, ctx, verifier))
        out.append(d)
    return out


# ---------------------------------------------------------------- metrics
def _rate(n: float, d: float) -> float | None:
    return round(n / d, 4) if d else None


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    roots = [r for res in results for r in res["roots"]]
    items = [it for res in results for it in res["items"]]
    claims = [it for it in items if it["failure_type"] not in ABSTAIN_TYPES]
    in_tax = [r for r in roots if r["in_taxonomy"]]
    n_roots = len(roots)

    def share(rs: list[dict[str, Any]], *verdicts: str) -> float | None:
        return _rate(sum(1 for r in rs if r["best_verdict"] in verdicts), len(rs))

    buckets = {}
    for level in ("high", "medium", "low"):
        b = [it for it in claims if it["confidence"] == level]
        buckets[level] = {
            "n": len(b),
            "right": _rate(sum(1 for it in b if it["verdict"] in ("correct", "right_symptom")), len(b)),
            "strict": _rate(sum(1 for it in b if it["verdict"] == "correct"), len(b)),
            "wrong": _rate(sum(1 for it in b if it["verdict"] == "wrong"), len(b)),
        }
    ece = None
    if claims:
        ece = round(sum(buckets[l]["n"] * abs((buckets[l]["right"] or 0) - NOMINAL[l]) for l in buckets if buckets[l]["n"]) / len(claims), 4)
    high = [it for it in items if it["confidence"] == "high"]
    false_conf = [it for it in high if it["verdict"] == "wrong"]
    wrong = [it for it in items if it["verdict"] == "wrong"]
    related = [it for it in items if it["confidence_vs_label"]]
    shown = [it for it in items if it["fix_shown"] and it["fix_hit"] is not None]
    blasts = [r["blast"] for r in roots if r["blast"]]
    negatives = [res for res in results if res["expected_roots"] == 0 and not res.get("unreadable_expected")]
    unreadable = [res for res in results if res.get("unreadable_expected")]
    multi = [res for res in results if res["expected_roots"] > 1 or res["reports"] > 1 or "one_cause" in res["tags"]]
    cols = [it for it in items if it["column_ok"] is not None]
    rules_ms = sorted(res.get("rules_ms", 0.0) for res in results)
    total_cost = sum(res.get("cost_usd", 0.0) for res in results)
    n_diag = len(items)
    escalated = sum(res.get("escalated", 0) for res in results)
    return {
        "cases": len(results), "labeled_roots": n_roots, "diagnoses": n_diag,
        "root_cause": {
            "strict_accuracy": share(roots, "correct"),
            "lenient_accuracy": share(roots, "correct", "right_symptom"),
            "strict_in_taxonomy": share(in_tax, "correct"),
            "lenient_in_taxonomy": share(in_tax, "correct", "right_symptom"),
            "abstained": share(roots, "abstain"), "missed": share(roots, "missed"),
            "wrong": share(roots, "wrong"),
            "column_accuracy": _rate(sum(1 for it in cols if it["column_ok"]), len(cols)),
            "misleading_token_hits": sum(1 for it in items if it["must_not_be_hit"]),
        },
        "grouping": {
            "cases_exact": _rate(sum(1 for res in results if res["grouping_exact"]), len(results)),
            "multi_failure_cases_exact": _rate(sum(1 for res in multi if res["grouping_exact"]), len(multi)),
            "roots_hidden_by_grouping": sum(1 for r in roots if r["hidden_by_grouping"]),
            "over_split_reports": sum(r["over_split"] for r in roots),
            "spurious_reports": sum(res["spurious"] for res in results),
            "blast_precision": _rate(sum(b["precision"] for b in blasts), len(blasts)),
            "blast_recall": _rate(sum(b["recall"] for b in blasts), len(blasts)),
            "reports_overclaiming_blast": sum(1 for b in blasts if b["over"]),
            "reports_counting_test_nodes": sum(1 for b in blasts if b.get("tests_counted")),
            "reports_with_blast": len(blasts),
        },
        "calibration": {
            "by_confidence": buckets, "ece_nominal_0.9_0.6_0.3": ece,
            "over_confident": _rate(sum(1 for it in related if it["confidence_vs_label"] == "over"), len(related)),
            "under_confident": _rate(sum(1 for it in related if it["confidence_vs_label"] == "under"), len(related)),
            "matches_label": _rate(sum(1 for it in related if it["confidence_vs_label"] == "ok"), len(related)),
        },
        "false_confident": {
            "high_confidence_diagnoses": len(high), "high_and_wrong": len(false_conf),
            "false_confident_rate": _rate(len(false_conf), len(high)),
            "share_of_wrong_that_were_high": _rate(len(false_conf), len(wrong)),
            "cases": sorted({res["id"] for res in results for it in res["items"] if it["confidence"] == "high" and it["verdict"] == "wrong"}),
        },
        "unreadable_inputs": {
            "cases": len(unreadable),
            "flagged": sum(1 for res in unreadable if res["unreadable_flagged"]),
            "with_a_diagnosis": sum(1 for res in unreadable if res["reports"]),
        },
        "false_positives": {
            "negative_cases": len(negatives),
            "cases_with_a_diagnosis": sum(1 for res in negatives if res["reports"]),
            "rate": _rate(sum(1 for res in negatives if res["reports"]), len(negatives)),
        },
        "fix": {
            "fixes_shown": sum(1 for it in items if it["fix_shown"]),
            "shown_on_labeled_roots": len(shown),
            "useful_when_shown": _rate(sum(1 for it in shown if it["fix_hit"]), len(shown)),
            "shown_on_wrong_diagnosis": sum(1 for it in items if it["fix_shown"] and it["verdict"] == "wrong"),
        },
        "clarity": {
            "max_lines": max((res["max_lines"] for res in results), default=0),
            "max_line_chars": max((res["max_line_chars"] for res in results), default=0),
            "mean_visible_words_per_case": round(sum(res["visible_words"] for res in results) / max(1, len([r for r in results if r["reports"]])), 1),
            "reports_with_unknown_location": sum(res["unknown_location"] for res in results),
        },
        "cost": {
            "total_usd": round(total_cost, 6),
            "per_diagnosis_usd": round(total_cost / n_diag, 6) if n_diag else 0.0,
            "per_correct_root_usd": round(total_cost / max(1, sum(1 for r in roots if r["best_verdict"] == "correct")), 6),
            "diagnoses_needing_agent": escalated, "escalation_rate": _rate(escalated, n_diag),
            "worst_case_if_all_escalated_usd": round(escalated * AGENT_CAP_USD, 2),
            "rules_ms_median": rules_ms[len(rules_ms) // 2] if rules_ms else 0.0, "rules_ms_max": rules_ms[-1] if rules_ms else 0.0,
        },
    }


def breakdown(results: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for res in results:
        for k in (as_list(res.get(key)) or ["-"]):
            groups[str(k)].append(res)
    out = {}
    for k, rs in sorted(groups.items()):
        roots = [r for res in rs for r in res["roots"]]
        out[k] = {
            "cases": len(rs), "roots": len(roots),
            "strict": _rate(sum(1 for r in roots if r["best_verdict"] == "correct"), len(roots)),
            "lenient": _rate(sum(1 for r in roots if r["best_verdict"] in ("correct", "right_symptom")), len(roots)),
            "wrong": _rate(sum(1 for r in roots if r["best_verdict"] == "wrong"), len(roots)),
        }
    return out


# ---------------------------------------------------------------- rendering
def pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.0f}%"


def render_markdown(results: list[dict[str, Any]], summary: dict[str, Any], mode: str) -> str:
    s = summary
    rc, g, c, fc, fp, fx, cl, co = (s[k] for k in ("root_cause", "grouping", "calibration", "false_confident", "false_positives", "fix", "clarity", "cost"))
    lines = [f"# runtriage evaluation ({mode})", "",
             f"{s['cases']} cases, {s['labeled_roots']} labeled root causes, {s['diagnoses']} diagnoses produced.", "",
             "| Metric | Value |", "|---|---|",
             f"| Root cause right (type and origin) | {pct(rc['strict_accuracy'])} ({pct(rc['strict_in_taxonomy'])} on types the tool knows) |",
             f"| Right or right symptom (type right, one hop off) | {pct(rc['lenient_accuracy'])} ({pct(rc['lenient_in_taxonomy'])}) |",
             f"| Abstained / missed / wrong | {pct(rc['abstained'])} / {pct(rc['missed'])} / {pct(rc['wrong'])} |",
             f"| Grouping exact (right number of reports, no duplicates) | {pct(g['cases_exact'])}; multi-failure cases {pct(g['multi_failure_cases_exact'])} |",
             f"| Roots hidden by grouping / over-split reports | {g['roots_hidden_by_grouping']} / {g['over_split_reports']} |",
             f"| Blast radius precision / recall | {pct(g['blast_precision'])} / {pct(g['blast_recall'])} ({g['reports_overclaiming_blast']} of {g['reports_with_blast']} reports name steps that are not downstream; {g['reports_counting_test_nodes']} also count test nodes) |",
             f"| Confidence matches label / too high / too low | {pct(c['matches_label'])} / {pct(c['over_confident'])} / {pct(c['under_confident'])} |",
             f"| Calibration error (nominal 0.9/0.6/0.3) | {c['ece_nominal_0.9_0.6_0.3']} |",
             f"| False-confident rate (high confidence and wrong) | {pct(fc['false_confident_rate'])} ({fc['high_and_wrong']} of {fc['high_confidence_diagnoses']}) |",
             f"| False positives on healthy runs | {fp['cases_with_a_diagnosis']} of {fp['negative_cases']} |",
             *([f"| Truncated, empty or missing run data flagged, with no invented diagnosis | {s['unreadable_inputs']['flagged']} of {s['unreadable_inputs']['cases']} flagged; {s['unreadable_inputs']['with_a_diagnosis']} produced a diagnosis |"]
               if s["unreadable_inputs"]["cases"] else []),
             f"| Shown fix is useful | {pct(fx['useful_when_shown'])} of {fx['shown_on_labeled_roots']}; {fx['shown_on_wrong_diagnosis']} shown on a wrong diagnosis |",
             f"| Report size | max {cl['max_lines']} lines, {cl['max_line_chars']} chars; {cl['mean_visible_words_per_case']} words per report on average |",
             f"| Cost | ${co['total_usd']} total; {pct(co['escalation_rate'])} of diagnoses need the agent (worst case ${co['worst_case_if_all_escalated_usd']} at the $0.25 cap) |",
             "", "## Accuracy by confidence the tool stated (claims only)", "",
             "| Confidence | Diagnoses | Right or right symptom | Wrong |", "|---|---|---|---|"]
    for level, b in c["by_confidence"].items():
        lines.append(f"| {level} | {b['n']} | {pct(b['right'])} | {pct(b['wrong'])} |")
    for key, title in (("source", "source"), ("difficulty", "difficulty"), ("tags", "tag")):
        lines += ["", f"## By {title}", "", f"| {title} | Cases | Roots | Right | Right or symptom | Wrong |", "|---|---|---|---|---|---|"]
        for k, v in breakdown(results, key).items():
            lines.append(f"| {k} | {v['cases']} | {v['roots']} | {pct(v['strict'])} | {pct(v['lenient'])} | {pct(v['wrong'])} |")
    lines += ["", "## Cases that went wrong", "", "| Case | What the tool said | Label | Verdict |", "|---|---|---|---|"]
    for res in results:
        labeled = ", ".join(f"{r['failure_type']}@{r['origin']}" for r in res["roots"]) or "no failure"
        said = "; ".join(f"{it['failure_type']}@{it['model']} ({it['confidence']})" for it in res["items"]) or "nothing"
        bad = [it["verdict"] for it in res["items"] if it["verdict"] == "wrong"] + [r["best_verdict"] for r in res["roots"] if r["best_verdict"] in ("missed", "abstain")]
        if res.get("unreadable_expected") and not (res["unreadable_flagged"] and not res["reports"]):
            bad = bad + ["not flagged" if not res["unreadable_flagged"] else "invented a diagnosis"]
        if bad or not res["grouping_exact"]:
            note = ", ".join(sorted(set(bad))) or "grouping"
            if not res["grouping_exact"] and "grouping" not in note:
                note += ", grouping"
            lines.append(f"| {res['id']} | {said} | {labeled} | {note} |")
    return "\n".join(lines) + "\n"


def render_verbose(results: list[dict[str, Any]]) -> str:
    out = []
    for res in results:
        out.append(f"{res['id']:<34} roots {res['expected_roots']} reports {res['reports']} grouping {'ok' if res['grouping_exact'] else 'NO'}")
        for it in res["items"]:
            out.append(f"    {it['verdict']:<14} {it['failure_type']}@{it['model']} {it['confidence']} (label: {it['confidence_vs_label']})")
        for r in res["roots"]:
            if r["best_verdict"] == "missed":
                out.append(f"    MISSED {r['failure_type']}@{r['origin']}" + (" (hidden by grouping)" if r["hidden_by_grouping"] else ""))
    return "\n".join(out)


# ---------------------------------------------------------------- command line
def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m runtriage.evalset", description=__doc__.split("\n\n")[0])
    p.add_argument("--cases", default=str(DEFAULT_CASES), help="directory of case files")
    p.add_argument("--only", help="run only cases whose id contains this text")
    p.add_argument("--json", help="write full results here")
    p.add_argument("--md", help="write the markdown summary here")
    p.add_argument("-v", "--verbose", action="store_true", help="print one block per case")
    p.add_argument("--agent", action="store_true", help="escalate symptoms to a model (costs money)")
    p.add_argument("--model", help="provider:model for --agent")
    p.add_argument("--verify-model", help="provider:model for a second opinion")
    p.add_argument("--yes-paid", action="store_true", help="confirm that a paid model run is approved")
    p.add_argument("--max-usd", type=float, default=0.50, help="stop starting new cases past this total (default 0.50)")
    args = p.parse_args(argv)

    cases = [c for c in load_cases(args.cases) if not args.only or args.only in c["id"]]
    provider = verifier = None
    mode = "rules layer only, offline"
    if args.agent:
        from .providers import DEFAULT_MODEL, make_provider

        spec = args.model or os.environ.get("RUNTRIAGE_MODEL") or DEFAULT_MODEL
        try:
            provider = make_provider(spec)
            verifier = make_provider(args.verify_model) if args.verify_model else None
        except ValueError as e:
            print(f"Agent unavailable: {e}", file=sys.stderr)
            return 2
        worst = len(cases) * AGENT_CAP_USD
        if not args.yes_paid:
            print(f"--agent calls a paid model ({spec}). Worst case is ${AGENT_CAP_USD} per escalated diagnosis, "
                  f"up to ${worst:.2f} here; --max-usd {args.max_usd} stops it earlier. Re-run with --yes-paid once approved.",
                  file=sys.stderr)
            return 2
        mode = f"rules + agent {spec}"

    results, spent = [], 0.0
    for case in cases:
        if provider is not None and spent >= args.max_usd:
            print(f"Stopped before {case['id']}: spent ${spent:.4f} of ${args.max_usd}.", file=sys.stderr)
            break
        res = run_case(case, provider, verifier)
        spent += res["cost_usd"]
        results.append(res)
    summary = summarize(results)
    md = render_markdown(results, summary, mode)
    if args.verbose:
        print(render_verbose(results), "\n")
    print(md)
    if args.json:
        Path(args.json).write_text(json.dumps({"mode": mode, "summary": summary, "results": results}, indent=2, default=str))
    if args.md:
        Path(args.md).write_text(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
