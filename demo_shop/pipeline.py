"""Dagster assets for the shop demo.

    pip install dagster
    cd demo_shop && dagster dev -f pipeline.py

`SHOP_BREAK` names a loader fault (`warehouse.FAULTS`). Data breaks are applied
before this process starts, by `run_scenario.py`, because they edit seeds and SQL.
`SHOP_TARGET` is `duckdb` (default) or `postgres`.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import dagster as dg

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import warehouse  # noqa: E402


@dg.asset
def extract_shop() -> str:
    """Pass the loader boundary. A fault raises; clean data is already on disk."""
    warehouse.load_all(os.environ.get("SHOP_BREAK") or None)
    return "landed"


@dg.asset
def shop_dbt(extract_shop: str) -> str:
    """dbt build of this project."""
    target = os.environ.get("SHOP_TARGET", "duckdb")
    out = subprocess.run(
        ["dbt", "build", "--profiles-dir", ".", "--target", target],
        cwd=ROOT, check=False,
    )
    if out.returncode != 0:
        raise RuntimeError(f"dbt build exited {out.returncode}")
    return extract_shop
