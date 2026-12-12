"""Compare today's order count with the history the generator recorded.

This is the same check `runtriage check` runs. The bench calls it after a
successful dbt build of a low-volume day.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from runtriage.anomalies import AnomalyCheck, diagnoses_from_anomalies, run_anomaly_checks
from runtriage.models import Diagnosis

REF = re.compile(r"\{\{\s*ref\('(\w+)'\)\s*\}\}")


def _query(db_path: Path):
    import duckdb

    def query(sql: str) -> list[dict]:
        sql = REF.sub(r"\1", sql)
        con = duckdb.connect(str(db_path), read_only=True)
        try:
            cur = con.execute(sql)
            names = [c[0] for c in cur.description]
            return [dict(zip(names, row)) for row in cur.fetchall()]
        finally:
            con.close()

    return query


def check(project: Path) -> list[Diagnosis]:
    history = json.loads((project / "volume_history.json").read_text())
    found, errors = run_anomaly_checks(
        [AnomalyCheck("row_count", model="orders_today", threshold=0.5, seasonality="none")],
        _query(project / "shop.duckdb"),
        history,
    )
    if errors:
        raise RuntimeError("; ".join(errors))
    return diagnoses_from_anomalies(found)
