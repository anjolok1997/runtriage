"""Silent checks against an in-memory warehouse. The shop bench covers the full build."""
from __future__ import annotations

import pytest

duckdb = pytest.importorskip("duckdb")

from runtriage.guardrails import check_read_only_sql
from runtriage.models import FailureType
from runtriage.report import brief_lines
from runtriage.watch import REF, inspect


def _query(con):
    def query(sql: str):
        sql = REF.sub(r"\1", sql)
        check_read_only_sql(sql)
        cur = con.execute(sql)
        names = [col[0] for col in cur.description]
        return [dict(zip(names, row)) for row in cur.fetchall()]

    return query


def _warehouse(fanout: bool = False, extra: bool = False, replay: bool = False, empty_cdc: bool = False, today: int = 20):
    con = duckdb.connect()
    customers = "id integer, email varchar" + (", legacy_code varchar" if extra else "")
    con.execute(f"create table raw_customers ({customers})")
    values = "(1, 'a@example.com', 'LEGACY')" if extra else "(1, 'a@example.com')"
    con.execute(f"insert into raw_customers values {values}")
    con.execute("create table raw_orders (id integer, order_date date)")
    con.execute("insert into raw_orders values (1, DATE '2026-11-27'), (2, DATE '2026-11-26')")
    con.execute("create table raw_cdc_orders (lsn integer, op varchar, emitted_at timestamp, order_id integer)")
    if empty_cdc:
        con.execute("insert into raw_cdc_orders values (1, 'I', TIMESTAMP '2026-11-26 08:00:00', 2)")
    else:
        con.execute(
            "insert into raw_cdc_orders values "
            "(1, 'I', TIMESTAMP '2026-11-27 08:00:00', 1), (2, 'I', TIMESTAMP '2026-11-26 08:00:00', 2)"
            + (", (3, 'I', TIMESTAMP '2026-11-27 09:00:00', 1)" if replay else "")
        )
    con.execute("create table stg_orders (order_id integer)")
    con.execute("insert into stg_orders values (1)")
    con.execute("create table orders (order_id integer)")
    con.execute("insert into orders values (1)" + (", (1)" if fanout else ""))
    con.execute("create table orders_today (order_id integer)")
    con.execute("insert into orders_today select 1 from range(?)", [today])
    manifest = {"nodes": {"model.shop.stg": {
        "columns": {"id": {}},
        "raw_code": "id email order_date lsn op emitted_at order_id",
    }}}
    history = {"row_count:orders_today": [20, 22, 18, 21]}
    return con, manifest, history


def test_a_normal_warehouse_is_not_flagged():
    con, manifest, history = _warehouse()
    assert inspect(_query(con), manifest, history) == []


def test_each_silent_failure_is_named_and_stays_a_symptom():
    cases = [
        (dict(fanout=True), FailureType.JOIN_FANOUT, "orders"),
        (dict(extra=True), FailureType.SCHEMA_DRIFT, "raw_customers"),
        (dict(replay=True), FailureType.CDC_DUPLICATE, "raw_cdc_orders"),
        (dict(empty_cdc=True), FailureType.CDC_GAP, "raw_cdc_orders"),
        (dict(today=2), FailureType.LOW_VOLUME, "orders_today"),
    ]
    for kwargs, ftype, model in cases:
        con, manifest, history = _warehouse(**kwargs)
        found = inspect(_query(con), manifest, history)
        assert [d.failure_type for d in found] == [ftype], kwargs
        assert found[0].model == model and found[0].needs_agent and found[0].suggested_fix is None
        assert len(brief_lines(found[0])) <= 5
