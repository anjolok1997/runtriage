"""Silent data-quality watcher: a run that succeeded can still have bad data.

`runtriage diagnose` starts from a failure. `runtriage watch` starts from a
successful build and looks for volume drops, CDC duplicates and empty windows,
join fanout, and columns the project never mentions. Every query is a single
read-only SELECT, checked by the same parser as the agent's SQL tool. What it
finds is a Diagnosis, so the report, the agent, and the guardrails are the
ones diagnose already uses.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .anomalies import (
    AnomalyCheck,
    AnomalyType,
    QueryFn,
    run_anomaly_checks,
)
from .guardrails import check_read_only_sql
from .models import Confidence, Diagnosis, FailureType

REF = re.compile(r"\{\{\s*ref\('(\w+)'\)\s*\}\}")
WORD = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")
SUCCEEDED = {"success", "pass", "succeeded"}


def _symptom(failure_type: FailureType, model: str, column: str | None, summary: str, evidence: str) -> Diagnosis:
    """A silent anomaly is a symptom: low confidence, no fix, the agent may continue."""
    return Diagnosis(
        failure_type=failure_type, model=model, column=column, summary=summary,
        evidence=[evidence], suggested_fix=None, confidence=Confidence.LOW,
        source="watch", needs_agent=True,
    )


def _rows(query: QueryFn, sql: str) -> list[dict[str, Any]]:
    check_read_only_sql(REF.sub(r"\1", sql))
    return query(sql)


def _value(query: QueryFn, sql: str) -> Any:
    rows = _rows(query, sql)
    if not rows:
        return None
    return next(iter(rows[0].values()))


def _tables(query: QueryFn) -> set[str]:
    rows = _rows(
        query,
        "select table_name from information_schema.tables where table_schema = 'main'",
    )
    return {str(row["table_name"]) for row in rows}


def _columns(query: QueryFn, table: str) -> list[str]:
    rows = _rows(
        query,
        "select column_name from information_schema.columns "
        f"where table_schema = 'main' and table_name = '{table}'",
    )
    return [str(row["column_name"]) for row in rows]


def known_names(manifest: dict[str, Any] | None) -> set[str]:
    """Column names the project already talks about: schema docs and model SQL."""
    names: set[str] = set()
    for node in (manifest or {}).get("nodes", {}).values():
        names.update((node.get("columns") or {}))
        names.update(WORD.findall(node.get("raw_code") or ""))
    return {name.lower() for name in names}


def run_succeeded(run_results: dict[str, Any] | None) -> bool | None:
    """True when every node passed, False when one failed, None when there is no result file."""
    if not run_results:
        return None
    statuses = [str(row.get("status", "")).lower() for row in run_results.get("results") or []]
    if not statuses:
        return None
    return all(status in SUCCEEDED for status in statuses)


def inspect(query: QueryFn, manifest: dict[str, Any] | None, history: dict[str, Any]) -> list[Diagnosis]:
    """Run the silent checks. `query` must already be read-only."""
    tables = _tables(query)
    found: list[Diagnosis] = []
    known = known_names(manifest)

    if "orders_today" in tables and history.get("row_count:orders_today"):
        anomalies, errors = run_anomaly_checks(
            [AnomalyCheck("row_count", model="orders_today", threshold=0.5, seasonality="none")],
            query, json.loads(json.dumps(history)),
        )
        if errors:
            raise RuntimeError("; ".join(errors))
        for anomaly in anomalies:
            if anomaly.anomaly_type != AnomalyType.ROW_COUNT_DROP:
                continue
            ftype = FailureType.EMPTY_INPUT if anomaly.empty else FailureType.LOW_VOLUME
            found.append(_symptom(
                ftype, anomaly.model, anomaly.column,
                anomaly.description, anomaly.evidence,
            ))

    if "raw_cdc_orders" in tables:
        dupes = _value(
            query,
            "select count(*) as n from ("
            "select order_id from raw_cdc_orders where op = 'I' "
            "group by order_id having count(*) > 1)",
        )
        if dupes:
            found.append(_symptom(
                FailureType.CDC_DUPLICATE, "raw_cdc_orders", "order_id",
                f"`raw_cdc_orders` has {dupes} order id(s) inserted more than once.",
                f"cdc insert duplicates: {dupes} order_id values with more than one op I",
            ))
        if "raw_orders" in tables:
            empty = _value(
                query,
                "select count(*) as n from raw_cdc_orders "
                "where cast(emitted_at as date) = (select max(order_date) from raw_orders)",
            )
            orders_that_day = _value(query, "select count(*) as n from raw_orders "
                                     "where order_date = (select max(order_date) from raw_orders)")
            if orders_that_day and empty == 0:
                found.append(_symptom(
                    FailureType.CDC_GAP, "raw_cdc_orders", "emitted_at",
                    "The latest order day has orders and no CDC events.",
                    "cdc empty window: 0 events on max(raw_orders.order_date)",
                ))

    if "orders" in tables and "stg_orders" in tables:
        built = _value(query, "select count(*) as n from orders")
        staged = _value(query, "select count(*) as n from stg_orders")
        if built is not None and staged is not None and built > staged:
            found.append(_symptom(
                FailureType.JOIN_FANOUT, "orders", "order_id",
                f"`orders` has {built} rows and `stg_orders` has {staged}.",
                f"row explosion: orders {built} > stg_orders {staged}",
            ))

    if known:
        for table in sorted(tables):
            if not table.startswith("raw_"):
                continue
            if not table.isidentifier():
                continue
            extra = [column for column in _columns(query, table) if column.lower() not in known]
            if extra:
                found.append(_symptom(
                    FailureType.SCHEMA_DRIFT, table, extra[0],
                    f"`{table}` has column(s) the project never mentions: {', '.join(extra)}.",
                    f"undeclared columns on {table}: {', '.join(extra)}",
                ))
    return found


def _duckdb_query(db_path: Path) -> QueryFn:
    import duckdb

    def query(sql: str) -> list[dict[str, Any]]:
        sql = REF.sub(r"\1", sql)
        check_read_only_sql(sql)
        con = duckdb.connect(str(db_path), read_only=True)
        try:
            cur = con.execute(sql)
            names = [col[0] for col in cur.description]
            return [dict(zip(names, row)) for row in cur.fetchall()]
        finally:
            con.close()

    return query


def watch_project(project_dir: str | Path, history_path: str | Path | None = None,
                  database: str | Path | None = None) -> list[Diagnosis]:
    """Inspect one successful project. Raises if the warehouse cannot be read."""
    project = Path(project_dir)
    manifest_path = project / "target" / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else None
    history_file = Path(history_path) if history_path else project / "volume_history.json"
    history = json.loads(history_file.read_text()) if history_file.exists() else {}
    if database is None:
        candidate = project / "shop.duckdb"
        if not candidate.exists():
            found = sorted(project.glob("*.duckdb"))
            if not found:
                raise FileNotFoundError(f"no duckdb warehouse in {project}")
            candidate = found[0]
        database = candidate
    return inspect(_duckdb_query(Path(database)), manifest, history)
