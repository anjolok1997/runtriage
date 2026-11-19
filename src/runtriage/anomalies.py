"""Data anomaly checks: a second trigger for triage, for runs that succeed with wrong data.

Row counts and null rates are compared with the project's own history, which
`runtriage check` records on every run (the median of recent normal values).
Freshness and negative-value checks need no history. A detected anomaly becomes a
low-confidence symptom Diagnosis, so it is reported and escalated like a failed step.
"""
from __future__ import annotations

import json
import re
import statistics
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from .guardrails import check_read_only_sql
from .models import Confidence, Diagnosis, FailureType

MIN_HISTORY = 3  # runs to record before a comparison means anything
WINDOW = 14  # recent runs that make up the baseline
IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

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
    model: str
    column: str | None = None
    threshold: float | None = None  # row_count: ratio to baseline (0.5); null_rate: absolute rise (0.1)
    max_age_hours: float | None = None  # freshness only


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


def _first_row(query: QueryFn, sql: str) -> list[Any]:
    rows = query(sql)
    return list(rows[0].values()) if rows else []


def _key(check: AnomalyCheck) -> str:
    return f"{check.check_type}:{check.model}" + (f".{check.column}" if check.column else "")


def _baseline(values: list[float]) -> float | None:
    recent = values[-WINDOW:]
    return statistics.median(recent) if len(recent) >= MIN_HISTORY else None


def _run_check(check: AnomalyCheck, query: QueryFn, history: dict[str, list[float]],
               now: datetime) -> Anomaly | None:
    for name in (check.model, check.column):
        if name is not None and not IDENTIFIER.match(name):
            raise CheckError(f"{name!r} is not a plain identifier")
    if check.check_type != "row_count" and not check.column:
        raise CheckError(f"a {check.check_type} check needs a column")
    ref = "{{ ref('" + check.model + "') }}"
    where = check.model + (f".{check.column}" if check.column else "")

    if check.check_type == "row_count":
        [count] = _first_row(query, f"select count(*) as n from {ref}")
        past = history.setdefault(_key(check), [])
        base = _baseline(past)
        ratio = check.threshold or 0.5
        if base and (count < base * ratio or count > base / ratio):
            kind = AnomalyType.ROW_COUNT_DROP if count < base else AnomalyType.ROW_COUNT_SPIKE
            return Anomaly(kind, check.model, None,
                           f"`{check.model}` has {count:,} rows, {count / base:.0%} of its usual {base:,.0f}.",
                           f"row_count {where}: now {count}, median of last {len(past[-WINDOW:])} runs {base:g}",
                           empty=count == 0)
        past.append(count)
        return None

    if check.check_type == "null_rate":
        total, nulls = _first_row(
            query, f"select count(*) as n, count(*) - count({check.column}) as nulls from {ref}")
        if not total:
            return None
        rate = nulls / total
        past = history.setdefault(_key(check), [])
        base = _baseline(past)
        if base is not None and rate - base > (check.threshold or 0.1):
            return Anomaly(AnomalyType.NULL_RATE_SPIKE, check.model, check.column,
                           f"`{where}` is {rate:.0%} null, up from its usual {base:.0%}.",
                           f"null_rate {where}: now {rate:.3f}, median of last {len(past[-WINDOW:])} runs {base:.3f}")
        past.append(rate)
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
            return Anomaly(AnomalyType.FRESHNESS_VIOLATION, check.model, check.column,
                           f"The newest `{where}` is {hours:.0f} hours old; the limit is {check.max_age_hours:g}.",
                           f"freshness {where}: latest value {latest.isoformat()}")
        return None

    if check.check_type == "negative":
        [negatives] = _first_row(query, f"select count(*) as n from {ref} where {check.column} < 0")
        if negatives:
            return Anomaly(AnomalyType.NEGATIVE_VALUES, check.model, check.column,
                           f"`{where}` has {negatives:,} negative values.",
                           f"negative {where}: {negatives} rows below zero")
        return None

    raise CheckError(f"unknown check_type {check.check_type!r}")


def run_anomaly_checks(checks: list[AnomalyCheck], query: QueryFn, history: dict[str, list[float]],
                       now: datetime | None = None) -> tuple[list[Anomaly], list[str]]:
    """Run every check. Returns (anomalies, errors) and adds normal measurements to `history`.

    An anomalous measurement is not recorded, so a bad day does not become the baseline.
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
    return [AnomalyCheck(**c) for c in json.loads(Path(path).read_text()).get("checks", [])]


def load_history(path: str | Path) -> dict[str, list[float]]:
    path = Path(path)
    return json.loads(path.read_text()) if path.exists() else {}


def save_history(history: dict[str, list[float]], path: str | Path, keep: int = 90) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({k: v[-keep:] for k, v in history.items()}, indent=2))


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
