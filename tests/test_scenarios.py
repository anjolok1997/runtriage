"""Integration tests: run real dbt builds on injected failures (needs dbt-duckdb)."""
import shutil
import tempfile
from pathlib import Path

import pytest
import yaml

from runtriage import rules
from runtriage.bench import prepare, run_dbt_build, run_scenario
from runtriage.adapters.dbt import collect
from runtriage.guardrails import Budget
from runtriage.knowledge import build_index
from runtriage.models import FailureType
from runtriage.tools import Toolbox

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(shutil.which("dbt") is None, reason="dbt not installed")


def test_renamed_column_is_caught_by_rules():
    r = run_scenario(ROOT / "demo_dbt", ROOT / "scenarios" / "01_renamed_column.yml")
    assert r["diagnosis"]["failure_type"] == "missing_column"
    assert r["diagnosis"]["model"] == "stg_orders"
    assert r["diagnosis"]["column"] == "customer_id"


def test_broken_ref_parse_error_without_run_results():
    r = run_scenario(ROOT / "demo_dbt", ROOT / "scenarios" / "06_broken_ref.yml")
    assert r["diagnosis"]["failure_type"] == "missing_relation"


def test_tools_on_filter_change_scenario():
    scenario = yaml.safe_load((ROOT / "scenarios" / "05_filter_change.yml").read_text())
    with tempfile.TemporaryDirectory() as tmp:
        project = prepare(ROOT / "demo_dbt", scenario, Path(tmp))
        run_dbt_build(project)
        ctx = collect(project)
        [d] = rules.diagnose(ctx)
        assert d.failure_type == FailureType.TEST_FAILURE and d.needs_agent

        tb = Toolbox(ctx, build_index(ctx.manifest, project / "incidents"), Budget(), profiles_dir=str(project))
        assert "where status = 'completed'" in tb.git_changes("models/staging/stg_orders.sql")
        assert tb.call("run_sql", {"sql": "delete from stg_orders"}).startswith("REFUSED")
        counts = tb.call("run_sql", {"sql": "select status, count(*) as n from {{ ref('raw_orders') }} group by 1"})
        assert "returned" in counts
        assert "stg_orders" in tb.call("search_knowledge", {"query": "stg_orders keeps every order status"})
