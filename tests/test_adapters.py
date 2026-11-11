"""Adapters and the neutral run record."""
import importlib.util
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from runtriage import report, rules
from runtriage.adapters.airflow import record_from_context
from runtriage.adapters.record import context_from_record
from runtriage.models import Confidence, FailureType

ROOT = Path(__file__).resolve().parent.parent
HAS_DAGSTER = importlib.util.find_spec("dagster") is not None


def _record(steps):
    return {"format": "runtriage/1", "source": "test", "run_id": "r1", "steps": steps}


def test_record_groups_cascade_under_root():
    ctx = context_from_record(_record([
        {"id": "a", "status": "failed", "error_type": "RateLimitError", "error": "HTTP 429", "upstream": []},
        {"id": "b", "status": "failed", "error": "upstream data missing", "upstream": ["a"]},
        {"id": "c", "status": "skipped", "upstream": ["b"]},
    ]))
    [d] = rules.diagnose(ctx)
    assert d.failure_type == FailureType.RATE_LIMITED and d.model == "a"
    assert set(d.related_failures) == {"b", "c"}


def test_record_rejects_unknown_format():
    with pytest.raises(ValueError):
        context_from_record({"format": "something/9", "steps": []})


@pytest.mark.parametrize("etype, error, expected, needs_agent", [
    ("HTTPError", "429 Client Error: Too Many Requests", FailureType.RATE_LIMITED, False),
    ("AuthError", "HTTP 401 Unauthorized: access token expired", FailureType.AUTH_FAILED, False),
    ("ReadTimeout", "HTTPSConnectionPool: Read timed out. (read timeout=30)", FailureType.TIMEOUT, False),
    ("ConnectionError", "Connection refused", FailureType.CONNECTION_ERROR, False),
    ("KeyError", "'review_text'", FailureType.BAD_PAYLOAD, True),
    ("ValueError", "0 rows to load into reviews_table", FailureType.EMPTY_INPUT, True),
])
def test_generic_signatures(etype, error, expected, needs_agent):
    ctx = context_from_record(_record([{"id": "s", "status": "failed", "error_type": etype, "error": error, "upstream": []}]))
    [d] = rules.diagnose(ctx)
    assert d.failure_type == expected and d.needs_agent == needs_agent


def test_report_is_at_most_five_lines_and_short():
    ctx = context_from_record(_record([
        {"id": "a", "status": "failed", "error_type": "E", "error": "HTTP 429 " + "x" * 2000, "upstream": []},
        {"id": "b", "status": "skipped", "upstream": ["a"]},
    ]))
    diagnoses = rules.diagnose(ctx)
    lines = report.brief_lines(diagnoses[0])
    assert len(lines) <= 5 and all(len(line) <= 230 for line in lines)
    assert report.visible_words(diagnoses) < 80


def test_airflow_adapter_with_stand_in_objects():
    """Stand-in objects only: this does not prove the adapter works on a real Airflow."""
    tasks = {"extract": set(), "load": {"extract"}}
    dag = SimpleNamespace(get_task=lambda tid: SimpleNamespace(upstream_task_ids=tasks[tid]))
    tis = [SimpleNamespace(task_id="extract", state="failed"), SimpleNamespace(task_id="load", state="upstream_failed")]
    context = {"dag": dag, "dag_run": SimpleNamespace(run_id="r", get_task_instances=lambda: tis),
               "task_instance": tis[0], "exception": TimeoutError("Read timed out")}
    [d] = rules.diagnose(context_from_record(record_from_context(context)))
    assert d.failure_type == FailureType.TIMEOUT and d.model == "extract" and d.related_failures == ["load"]


@pytest.mark.skipif(not HAS_DAGSTER, reason="dagster not installed")
@pytest.mark.parametrize("scenario, ftype, step, confidence", [
    ("rate_limit", FailureType.RATE_LIMITED, "raw_reviews", Confidence.HIGH),
    ("expired_token", FailureType.AUTH_FAILED, "raw_reviews", Confidence.HIGH),
    ("renamed_field", FailureType.BAD_PAYLOAD, "clean_reviews", Confidence.MEDIUM),
    ("empty_response", FailureType.EMPTY_INPUT, "reviews_table", Confidence.LOW),
])
def test_dagster_demo_scenarios(tmp_path, scenario, ftype, step, confidence):
    """Runs the real Dagster demo pipeline in a subprocess and diagnoses the record."""
    out = tmp_path / "run.json"
    subprocess.run([sys.executable, str(ROOT / "demo_dagster" / "run_scenario.py"), scenario, str(out)],
                   check=True, capture_output=True, timeout=300)
    import json
    [d] = rules.diagnose(context_from_record(json.loads(out.read_text())))
    assert (d.failure_type, d.model, d.confidence) == (ftype, step, confidence)
