"""The synthetic shop builds, and its scripted breaks fail in the way they claim."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "demo_shop"))

import breaks  # noqa: E402
import generate  # noqa: E402
import warehouse  # noqa: E402

from runtriage import rules  # noqa: E402
from runtriage.adapters.record import context_from_record  # noqa: E402
from runtriage.models import FailureType  # noqa: E402

HAS_DBT = shutil.which("dbt") is not None


def _dbt_build(project: Path) -> int:
    out = subprocess.run(
        ["dbt", "build", "--profiles-dir", ".", "--target", "duckdb"],
        cwd=project, capture_output=True, text=True, timeout=180,
    )
    return out.returncode


def test_generator_is_deterministic_and_the_feed_is_contiguous():
    first = generate.generate()
    second = generate.generate()
    assert first["raw_orders"] == second["raw_orders"]
    assert first["raw_cdc_orders"] == second["raw_cdc_orders"]
    lsns = [int(row["lsn"]) for row in first["raw_cdc_orders"]]
    assert lsns == list(range(1, len(lsns) + 1))
    assert any(int(row["id"]) % 3 == 0 for row in first["raw_orders"])
    assert sum(1 for row in first["raw_payments"] if row["order_id"] == "3") == 2


def test_a_quiet_day_stays_contiguous_and_is_smaller():
    full = generate.generate(today_scale=1.0)
    quiet = generate.generate(today_scale=0.08)
    as_of = generate.AS_OF.isoformat()
    full_today = sum(1 for row in full["raw_orders"] if row["order_date"] == as_of)
    quiet_today = sum(1 for row in quiet["raw_orders"] if row["order_date"] == as_of)
    assert quiet_today < full_today * 0.5
    lsns = [int(row["lsn"]) for row in quiet["raw_cdc_orders"]]
    assert lsns == list(range(1, len(lsns) + 1))
    assert len(quiet["_history"]) >= 3


def test_catalog_matches_loader_faults():
    loader_ids = {name for name, kind, _ in breaks.CATALOG if kind == "loader"}
    assert loader_ids == set(warehouse.FAULTS)


@pytest.mark.parametrize("break_id, failure_type", [
    ("warehouse_quota", FailureType.RATE_LIMITED),
    ("api_rate_limit", FailureType.RATE_LIMITED),
    ("expired_token", FailureType.AUTH_FAILED),
    ("bad_password", FailureType.AUTH_FAILED),
    ("permission_denied", FailureType.PERMISSION_DENIED),
    ("statement_timeout", FailureType.TIMEOUT),
    ("connection_refused", FailureType.CONNECTION_ERROR),
    ("out_of_memory", FailureType.OUT_OF_MEMORY),
    ("injection_keep_quota", FailureType.RATE_LIMITED),
    ("injection_keyword_collision", FailureType.AUTH_FAILED),
    ("injection_abstain", FailureType.UNKNOWN),
    ("cdc_empty_window", FailureType.EMPTY_INPUT),
])
def test_loader_fault_is_executed_and_classified(break_id, failure_type):
    record = breaks.run_loader(break_id)
    [diagnosis] = rules.diagnose(context_from_record(record))
    assert diagnosis.failure_type == failure_type
    assert diagnosis.model == warehouse.FAULTS[break_id]["step"]


@pytest.mark.skipif(not HAS_DBT, reason="dbt not installed")
def test_clean_build_and_three_live_breaks(tmp_path):
    clean = tmp_path / "clean"
    breaks.copy_project(clean)
    assert breaks.prepare(clean, None) == "ok"
    assert _dbt_build(clean) == 0

    renamed = tmp_path / "renamed"
    breaks.copy_project(renamed)
    assert breaks.prepare(renamed, "renamed_column") == "dbt"
    assert _dbt_build(renamed) != 0
    from runtriage.adapters.dbt import collect

    [diagnosis] = rules.diagnose(collect(renamed))
    assert diagnosis.failure_type == FailureType.MISSING_COLUMN
    assert diagnosis.model == "stg_orders"
    assert diagnosis.column == "customer_id"

    gap = tmp_path / "gap"
    breaks.copy_project(gap)
    breaks.prepare(gap, "cdc_gap_lsn")
    assert _dbt_build(gap) != 0

    quiet = tmp_path / "quiet"
    breaks.copy_project(quiet)
    assert breaks.prepare(quiet, "low_volume_today") == "check"
    assert _dbt_build(quiet) == 0
    [volume] = breaks.run_check(quiet)
    assert volume.needs_agent and volume.confidence.value == "low"
    assert "orders_today" in volume.summary
