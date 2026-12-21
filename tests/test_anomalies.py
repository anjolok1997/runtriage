"""Data anomaly checks: measured against the project's own recorded history."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from runtriage import anomalies, cli, report
from runtriage.anomalies import AnomalyCheck, diagnoses_from_anomalies, run_anomaly_checks
from runtriage.models import FailureType


def fake_query(answers: dict[str, list]):
    """Answer a query by the first key found in its SQL."""
    def query(sql: str):
        for needle, values in answers.items():
            if needle in sql:
                return [dict(enumerate(values))]
        raise RuntimeError("no such table")
    return query


def test_row_count_needs_a_baseline_then_flags_a_drop_without_learning_from_it():
    check = [AnomalyCheck("row_count", "orders")]
    history: dict[str, list[float]] = {}
    for _ in range(3):
        found, errors = run_anomaly_checks(check, fake_query({"orders": [1000]}), history)
        assert found == [] and errors == []
    assert [e["v"] for e in history["row_count:orders"]] == [1000, 1000, 1000]

    [a], errors = run_anomaly_checks(check, fake_query({"orders": [200]}), history)
    assert errors == [] and a.model == "orders" and "20%" in a.description
    # Recorded, but marked: the bad value is not the new normal.
    assert history["row_count:orders"][-1]["v"] == 200 and history["row_count:orders"][-1]["flagged"]
    [b], _ = run_anomaly_checks(check, fake_query({"orders": [200]}), history)
    assert "1000" in b.evidence


def test_null_rate_spike_and_freshness_and_negatives():
    history = {"null_rate:orders.customer_id": [0.01, 0.01, 0.02]}
    now = datetime(2026, 11, 18, 12, tzinfo=timezone.utc)
    stale = (now - timedelta(hours=30)).isoformat()
    checks = [
        AnomalyCheck("null_rate", "orders", "customer_id"),
        AnomalyCheck("freshness", "orders", "created_at", max_age_hours=24),
        AnomalyCheck("negative", "orders", "amount"),
    ]
    query = fake_query({"customer_id": [1000, 400], "created_at": [stale], "amount": [7]})
    found, errors = run_anomaly_checks(checks, query, history, now=now)
    assert errors == []
    assert [a.anomaly_type.value for a in found] == ["null_rate_spike", "freshness_violation", "negative_values"]


def test_a_check_that_cannot_run_is_reported_not_swallowed():
    checks = [
        AnomalyCheck("row_count", "orders; drop table orders"),
        AnomalyCheck("row_count", "missing_model"),
        AnomalyCheck("freshness", "orders", "created_at"),
    ]
    found, errors = run_anomaly_checks(checks, fake_query({}), {})
    assert found == [] and len(errors) == 3
    assert "not a plain identifier" in errors[0] and "no such table" in errors[1] and "max_age_hours" in errors[2]


def test_anomaly_becomes_a_five_line_symptom():
    history = {"row_count:orders": [1000, 1000, 1000]}
    found, _ = run_anomaly_checks([AnomalyCheck("row_count", "orders")], fake_query({"orders": [0]}), history)
    [d] = diagnoses_from_anomalies(found)
    assert d.failure_type == FailureType.EMPTY_INPUT and d.needs_agent and d.suggested_fix is None
    lines = report.brief_lines(d)
    assert len(lines) <= 5 and "Symptom only" in " ".join(lines)


def test_check_command_records_history_and_reports(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".runtriage").mkdir()
    (tmp_path / ".runtriage" / "checks.json").write_text(json.dumps(
        {"checks": [{"check_type": "row_count", "model": "orders"}]}))
    rows = [1000]
    monkeypatch.setattr(anomalies, "dbt_query", lambda project_dir, profiles_dir=None: fake_query({"orders": rows}))

    for _ in range(3):
        assert cli.main(["check"]) == 0
    assert "baseline" in capsys.readouterr().out
    rows[0] = 100
    assert cli.main(["check"]) == 1
    out = capsys.readouterr().out
    assert "check_failed in orders" in out and "10%" in out
    saved = json.loads((tmp_path / ".runtriage" / "history.json").read_text())["row_count:orders"]
    assert [(e["v"], e["flagged"]) for e in saved] == [(1000, False)] * 3 + [(100, True)]
    assert all("at" in e for e in saved)


# ---------- baselines that know about weekdays ----------

def _weeks(weekday_value: float, weekend_value: float, weeks: int = 3, end=datetime(2026, 11, 22, 6, tzinfo=timezone.utc)):
    """`weeks` weeks of daily history ending the day before `end`; weekends smaller."""
    out = []
    for back in range(weeks * 7, 0, -1):
        day = end - timedelta(days=back)
        small = day.weekday() >= 5
        out.append({"v": weekend_value if small else weekday_value, "at": day.isoformat(), "flagged": small})
    return out


def test_a_table_that_is_always_small_at_weekends_is_not_flagged_on_saturday():
    saturday = datetime(2026, 11, 28, 6, tzinfo=timezone.utc)
    history = {"row_count:orders": _weeks(1000, 300, end=saturday)}
    found, _ = run_anomaly_checks([AnomalyCheck("row_count", "orders")], fake_query({"orders": [310]}),
                                  history, now=saturday)
    assert found == []


def test_a_real_monday_drop_is_still_flagged_against_past_mondays():
    monday = datetime(2026, 11, 23, 6, tzinfo=timezone.utc)
    history = {"row_count:orders": _weeks(1000, 300, end=monday)}
    [a], _ = run_anomaly_checks([AnomalyCheck("row_count", "orders")], fake_query({"orders": [200]}),
                                history, now=monday)
    assert "median of 3 Monday runs 1000" in a.evidence


def test_seasonality_none_compares_with_recent_runs_only():
    saturday = datetime(2026, 11, 28, 6, tzinfo=timezone.utc)
    history = {"row_count:orders": _weeks(1000, 300, end=saturday)}
    [a], _ = run_anomaly_checks([AnomalyCheck("row_count", "orders", seasonality="none")],
                                fake_query({"orders": [310]}), history, now=saturday)
    assert "median of last 10 runs 1000" in a.evidence  # weekends were flagged, so not in the baseline


def test_history_written_before_timestamps_still_loads():
    history = {"row_count:orders": [1000, 1000, 1000]}
    [a], _ = run_anomaly_checks([AnomalyCheck("row_count", "orders")], fake_query({"orders": [100]}), history)
    assert "median of last 3 runs 1000" in a.evidence


# ---------- checks without dbt: straight against a database ----------

def _sqlite(tmp_path, rows: int):
    import sqlite3

    path = tmp_path / "warehouse.db"
    con = sqlite3.connect(path)
    con.execute("create table if not exists orders (id integer, amount real)")
    con.execute("delete from orders")
    con.executemany("insert into orders values (?, ?)", [(i, 10.0) for i in range(rows)])
    con.commit()
    con.close()
    return f"sqlite:///{path}"


def test_table_checks_run_against_a_sqlite_database(tmp_path):
    query = anomalies.sql_query(_sqlite(tmp_path, 1000))
    history: dict = {}
    check = [AnomalyCheck("row_count", table="orders")]
    for _ in range(3):
        assert run_anomaly_checks(check, query, history) == ([], [])
    query = anomalies.sql_query(_sqlite(tmp_path, 100))
    [a], errors = run_anomaly_checks(check, query, history)
    assert errors == [] and a.model == "orders" and "10%" in a.description


def test_the_sqlite_connection_is_read_only_and_writes_are_refused(tmp_path):
    query = anomalies.sql_query(_sqlite(tmp_path, 5))
    import pytest

    with pytest.raises(Exception):
        query("delete from orders")
    assert query("select count(*) as n from orders") == [{"n": 5}]


def test_a_check_needs_a_model_or_a_table():
    _, [error] = run_anomaly_checks([AnomalyCheck("row_count")], fake_query({}), {})
    assert "model or a table" in error


def test_check_command_with_a_database_url(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "checks.json").write_text(json.dumps({"checks": [{"check_type": "row_count", "table": "orders"}]}))
    url = _sqlite(tmp_path, 1000)
    for _ in range(3):
        assert cli.main(["check", "--checks", "checks.json", "--database-url", url]) == 0
    _sqlite(tmp_path, 50)
    assert cli.main(["check", "--checks", "checks.json", "--database-url", url]) == 1
    assert "check_failed in orders" in capsys.readouterr().out


def test_session_guards_postgres_is_read_only_with_timeout():
    from runtriage.anomalies import session_guards

    guards = session_guards("postgresql", timeout_ms=5000)
    assert guards == ["SET LOCAL statement_timeout = 5000", "SET TRANSACTION READ ONLY"]
    assert session_guards("sqlite") == []
    assert session_guards("snowflake") == []


def test_sqlalchemy_path_runs_guards_before_the_query(monkeypatch):
    """A fake PostgreSQL connection records the order: guards first, then the query. Not a live Postgres."""
    sqlalchemy = pytest.importorskip("sqlalchemy")
    from types import SimpleNamespace

    from runtriage import anomalies

    seen = []

    class FakeCon:
        dialect = SimpleNamespace(name="postgresql")

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            seen.append("rollback")

        def execute(self, stmt):
            seen.append(str(stmt))
            return [SimpleNamespace(_mapping={"n": 1})]

    monkeypatch.setattr(sqlalchemy, "create_engine", lambda url: SimpleNamespace(connect=FakeCon))
    query = anomalies.sql_query("postgresql://ro@host/db")
    assert query("select count(*) as n from orders") == [{"n": 1}]
    assert seen == ["SET LOCAL statement_timeout = 30000", "SET TRANSACTION READ ONLY",
                    "select count(*) as n from orders", "rollback"]


def test_sqlalchemy_path_still_refuses_writes_and_reads(tmp_path):
    pytest.importorskip("sqlalchemy")
    from runtriage import anomalies
    from runtriage.guardrails import GuardrailError

    query = anomalies.sql_query(f"sqlite+pysqlite:///{tmp_path / 'x.db'}")
    assert query("select 1 as n") == [{"n": 1}]
    with pytest.raises(GuardrailError):
        query("drop table t")
