"""Data anomaly checks: a second trigger for triage, for runs that succeed with wrong data.

Row counts and null rates are compared with the project's own history, which
`runtriage check` records on every run. The baseline is the median of the same weekday
once three of them exist (so a table that is always small at weekends is not flagged),
otherwise the median of recent unflagged runs. Freshness and negative-value checks need
no history. A detected anomaly becomes a low-confidence symptom Diagnosis, so it is
reported and escalated like a failed step.

Checks run through dbt (`model`) or straight against a database (`table` plus
`--database-url`).
"""
from __future__ import annotations

import json
import re
import sqlite3
import statistics
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from .guardrails import check_read_only_sql
from .models import Confidence, Diagnosis, FailureType
from .state import atomic_write_text, read_json

MIN_HISTORY = 3  # runs to record before a comparison means anything
WINDOW = 14  # recent runs that make up the everyday baseline
WINDOW_WEEKS = 8  # how far back same-weekday values count
IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\Z")
TABLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?\Z")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

QueryFn = Callable[[str], list[dict[Any, Any]]]


class AnomalyType(str, Enum):
    ROW_COUNT_DROP = "row_count_drop"
    ROW_COUNT_SPIKE = "row_count_spike"
    NULL_RATE_SPIKE = "null_rate_spike"
    FRESHNESS_VIOLATION = "freshness_violation"
    NEGATIVE_VALUES = "negative_values"


@dataclass
class AnomalyCheck:
    check_type: str  # row_count | null_rate | freshness | negative
    model: str | None = None  # a dbt model, read through {{ ref() }}
    column: str | None = None
    threshold: float | None = None  # row_count: ratio to baseline (0.5); null_rate: absolute rise (0.1)
    max_age_hours: float | None = None  # freshness only
    table: str | None = None  # instead of model: a table (or schema.table) read with --database-url
    seasonality: str = "weekday"  # "weekday": compare with the same weekday once enough exist; "none"

    @property
    def name(self) -> str:
        return self.model or self.table or "?"


@dataclass
class Anomaly:
    anomaly_type: AnomalyType
    model: str
    column: str | None
    description: str
    evidence: str
    empty: bool = False  # the step produced no rows at all


class CheckError(Exception):
    """A check that could not run. Reported to the user: it is not 'no anomaly'."""


def dbt_query(project_dir: str, profiles_dir: str | None = None) -> QueryFn:
    """Read-only queries through `dbt show`, using the project's own connection."""
    def query(sql: str) -> list[dict[Any, Any]]:
        check_read_only_sql(re.sub(r"\{\{[^{}]*\}\}", "__dbt_ref__", sql))
        cmd = ["dbt", "--quiet", "show", "--inline", sql, "--output", "json", "--limit", "1"]
        if profiles_dir:
            cmd += ["--profiles-dir", profiles_dir]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, cwd=project_dir, timeout=120)
        except FileNotFoundError as e:
            raise CheckError("dbt is not installed in this environment") from e
        if out.returncode != 0:
            raise CheckError((out.stdout + out.stderr).strip()[-300:])
        return json.loads(out.stdout)["show"]
    return query


def sql_query(url: str) -> QueryFn:
    """Read-only queries straight against a database, for checks that do not go through dbt.

    `sqlite:///path` uses Python's sqlite3, opened read-only. Any other SQLAlchemy URL
    (postgresql://, snowflake://, ...) needs `pip install "runtriage[sql]"` plus the driver."""
    if url.startswith("sqlite:///"):
        path = url[len("sqlite:///"):]

        def query(sql: str) -> list[dict[Any, Any]]:
            check_read_only_sql(sql)
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                cur = con.execute(sql)
                names = [c[0] for c in cur.description or []]
                return [dict(zip(names, row)) for row in cur.fetchall()]
            except sqlite3.Error as e:
                raise CheckError(str(e)) from e
            finally:
                con.close()
        return query

    try:
        import sqlalchemy
    except ImportError as e:
        raise CheckError(f'{url.split(":")[0]} URLs need SQLAlchemy: pip install "runtriage[sql]"') from e
    engine = sqlalchemy.create_engine(url)

    def query(sql: str) -> list[dict[Any, Any]]:
        check_read_only_sql(sql)
        try:
            with engine.connect() as con:
                for statement in session_guards(con.dialect.name):
                    con.execute(sqlalchemy.text(statement))
                return [dict(row._mapping) for row in con.execute(sqlalchemy.text(sql))]
        except sqlalchemy.exc.SQLAlchemyError as e:
            raise CheckError(str(e).splitlines()[0]) from e
    return query


SQL_TIMEOUT_MS = 30_000


def session_guards(dialect: str, timeout_ms: int = SQL_TIMEOUT_MS) -> list[str]:
    """Statements that make the database itself refuse writes and cap query time.

    Run first in each transaction, before the query. The SQL parser is a second line of defence;
    these are enforced by the server. PostgreSQL only: other databases get the parser and
    whatever read-only account the URL logs in with. The transaction is rolled back on exit, so
    both settings end with it."""
    if dialect == "postgresql":
        return [f"SET LOCAL statement_timeout = {int(timeout_ms)}", "SET TRANSACTION READ ONLY"]
    return []


def _first_row(query: QueryFn, sql: str) -> list[Any]:
    rows = query(sql)
    return list(rows[0].values()) if rows else []


def _key(check: AnomalyCheck) -> str:
    return f"{check.check_type}:{check.name}" + (f".{check.column}" if check.column else "")


def _entry(e: Any) -> dict[str, Any]:
    """History written before timestamps was a bare number: unflagged, weekday unknown."""
    return e if isinstance(e, dict) else {"v": e, "at": None, "flagged": False}


def _baseline(past: list[Any], now: datetime, seasonality: str) -> tuple[float, str] | None:
    """(baseline, how it was computed), or None while history is too short.

    Same weekday first: every recorded value for that weekday in the last WINDOW_WEEKS,
    flagged or not, so a weekly pattern becomes normal after about three weeks while the
    median keeps one bad day from moving it. Otherwise the median of the last WINDOW runs,
    leaving out flagged values, so a bad day does not become the baseline."""
    entries = [_entry(e) for e in past]
    if seasonality != "none":
        cutoff = now - timedelta(weeks=WINDOW_WEEKS)
        same = [e["v"] for e in entries if e["at"] and (at := datetime.fromisoformat(e["at"])) >= cutoff
                and at.weekday() == now.weekday()]
        if len(same) >= MIN_HISTORY:
            return statistics.median(same), f"median of {len(same)} {DAYS[now.weekday()]} runs"
    recent = [e["v"] for e in entries[-WINDOW:] if not e.get("flagged")]
    if len(recent) >= MIN_HISTORY:
        return statistics.median(recent), f"median of last {len(recent)} runs"
    return None


def _record(past: list[Any], value: float, now: datetime, flagged: bool) -> None:
    past.append({"v": value, "at": now.isoformat(), "flagged": flagged})


def _run_check(check: AnomalyCheck, query: QueryFn, history: dict[str, list[float]],
               now: datetime) -> Anomaly | None:
    if not check.model and not check.table:
        raise CheckError("a check needs a model or a table")
    for name in (check.model, check.column):
        if name is not None and not IDENTIFIER.match(name):
            raise CheckError(f"{name!r} is not a plain identifier")
    if check.table is not None and not TABLE.match(check.table):
        raise CheckError(f"{check.table!r} is not a plain table or schema.table name")
    if check.check_type != "row_count" and not check.column:
        raise CheckError(f"a {check.check_type} check needs a column")
    ref = check.table if check.table and not check.model else "{{ ref('" + check.model + "') }}"
    model = check.name
    where = model + (f".{check.column}" if check.column else "")

    if check.check_type == "row_count":
        [count] = _first_row(query, f"select count(*) as n from {ref}")
        past = history.setdefault(_key(check), [])
        found = _baseline(past, now, check.seasonality)
        ratio = check.threshold or 0.5
        if found and found[0] and (count < found[0] * ratio or count > found[0] / ratio):
            base, how = found
            _record(past, count, now, flagged=True)
            kind = AnomalyType.ROW_COUNT_DROP if count < base else AnomalyType.ROW_COUNT_SPIKE
            return Anomaly(kind, model, None,
                           f"`{model}` has {count:,} rows, {count / base:.0%} of its usual {base:,.0f}.",
                           f"row_count {where}: now {count}, {how} {base:g}", empty=count == 0)
        _record(past, count, now, flagged=False)
        return None

    if check.check_type == "null_rate":
        total, nulls = _first_row(
            query, f"select count(*) as n, count(*) - count({check.column}) as nulls from {ref}")
        if not total:
            return None
        rate = nulls / total
        past = history.setdefault(_key(check), [])
        found = _baseline(past, now, check.seasonality)
        if found is not None and rate - found[0] > (check.threshold or 0.1):
            base, how = found
            _record(past, rate, now, flagged=True)
            return Anomaly(AnomalyType.NULL_RATE_SPIKE, model, check.column,
                           f"`{where}` is {rate:.0%} null, up from its usual {base:.0%}.",
                           f"null_rate {where}: now {rate:.3f}, {how} {base:.3f}")
        _record(past, rate, now, flagged=False)
        return None

    if check.check_type == "freshness":
        if not check.max_age_hours:
            raise CheckError("a freshness check needs max_age_hours")
        [latest] = _first_row(query, f"select max({check.column}) as latest from {ref}")
        if latest is None:
            return None
        latest = datetime.fromisoformat(str(latest).replace("Z", "+00:00"))
        if latest.tzinfo is None:  # warehouse timestamps without a zone are taken as UTC
            latest = latest.replace(tzinfo=timezone.utc)
        age = now - latest
        if age > timedelta(hours=check.max_age_hours):
            hours = age.total_seconds() / 3600
            return Anomaly(AnomalyType.FRESHNESS_VIOLATION, model, check.column,
                           f"The newest `{where}` is {hours:.0f} hours old; the limit is {check.max_age_hours:g}.",
                           f"freshness {where}: latest value {latest.isoformat()}")
        return None

    if check.check_type == "negative":
        [negatives] = _first_row(query, f"select count(*) as n from {ref} where {check.column} < 0")
        if negatives:
            return Anomaly(AnomalyType.NEGATIVE_VALUES, model, check.column,
                           f"`{where}` has {negatives:,} negative values.",
                           f"negative {where}: {negatives} rows below zero")
        return None

    raise CheckError(f"unknown check_type {check.check_type!r}")


def run_anomaly_checks(checks: list[AnomalyCheck], query: QueryFn, history: dict[str, list[float]],
                       now: datetime | None = None) -> tuple[list[Anomaly], list[str]]:
    """Run every check. Returns (anomalies, errors) and records each measurement in `history`.

    An anomalous measurement is recorded as flagged: it is left out of the everyday
    baseline, so a bad day does not become the new normal.
    """
    now = now or datetime.now(timezone.utc)
    anomalies, errors = [], []
    for check in checks:
        try:
            found = _run_check(check, query, history, now)
        except Exception as e:  # one broken check must not hide the others
            errors.append(f"{_key(check)}: {e}")
            continue
        if found:
            anomalies.append(found)
    return anomalies, errors


def baselines_pending(checks: list[AnomalyCheck], history: dict[str, list[float]]) -> list[str]:
    """Checks that are still recording history and cannot flag anything yet."""
    return [f"{_key(c)} ({len(history.get(_key(c), []))} of {MIN_HISTORY} runs)" for c in checks
            if c.check_type in ("row_count", "null_rate") and len(history.get(_key(c), [])) < MIN_HISTORY]


def load_checks(path: str | Path) -> list[AnomalyCheck]:
    try:
        data = json.loads(Path(path).read_text())
        return [AnomalyCheck(**c) for c in data.get("checks", [])]
    except (OSError, ValueError, TypeError, AttributeError) as e:
        raise CheckError(f"checks config {path} is not usable: {e}") from e


def load_history(path: str | Path) -> dict[str, list[float]]:
    return read_json(path, {})


def save_history(history: dict[str, list[float]], path: str | Path, keep: int = 90) -> None:
    atomic_write_text(path, json.dumps({k: v[-keep:] for k, v in history.items()}, indent=2))


def diagnoses_from_anomalies(anomalies: list[Anomaly]) -> list[Diagnosis]:
    """An anomaly is a symptom: the cause is not known, so no fix is proposed."""
    out = []
    for a in anomalies:
        if a.anomaly_type == AnomalyType.NULL_RATE_SPIKE:
            ftype = FailureType.SOURCE_DATA_NULLS
        elif a.empty:
            ftype = FailureType.EMPTY_INPUT
        else:
            ftype = FailureType.CHECK_FAILED
        out.append(Diagnosis(
            failure_type=ftype, model=a.model, column=a.column,
            summary=f"{a.description} The cause is not known yet.",
            evidence=[a.evidence], suggested_fix=None, confidence=Confidence.LOW,
            source="checks", needs_agent=True,
        ))
    return out
