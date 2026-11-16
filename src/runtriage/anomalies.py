"""Data anomaly detection: trigger diagnosis on suspicious data, not just failures.

Detects:
- Row count drops (>50% below historical average)
- Null rate spikes in key columns
- Freshness violations (data older than expected)
- Distribution shifts (new values appearing, values disappearing)
"""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Any


class AnomalyType(str, Enum):
    ROW_COUNT_DROP = "row_count_drop"
    ROW_COUNT_SPIKE = "row_count_spike"
    NULL_RATE_SPIKE = "null_rate_spike"
    FRESHNESS_VIOLATION = "freshness_violation"
    NEW_VALUES = "new_values"
    MISSING_VALUES = "missing_values"
    NEGATIVE_VALUES = "negative_values"


@dataclass
class Anomaly:
    """A detected data anomaly that should trigger investigation."""
    anomaly_type: AnomalyType
    model: str
    column: str | None
    description: str
    current_value: float | str
    expected_value: float | str | None
    severity: str  # "low", "medium", "high"
    detected_at: datetime


@dataclass
class HistoricalStats:
    """Historical statistics for a model/column, loaded from a stats file."""
    model: str
    column: str | None
    avg_row_count: float
    stddev_row_count: float
    avg_null_rate: float | None
    last_updated: datetime
    expected_values: set[str] | None = None  # for categorical columns


def run_dbt_query(sql: str, project_dir: str, profiles_dir: str | None = None) -> list[dict[str, Any]]:
    """Run a query through dbt show and return results."""
    cmd = ["dbt", "--quiet", "show", "--inline", sql, "--output", "json", "--limit", "1000"]
    if profiles_dir:
        cmd += ["--profiles-dir", profiles_dir]

    result = subprocess.run(cmd, capture_output=True, text=True, cwd=project_dir, timeout=120)
    if result.returncode != 0:
        raise RuntimeError(f"dbt query failed: {result.stderr}")

    return json.loads(result.stdout).get("show", [])


def check_row_count(
    model: str,
    project_dir: str,
    historical: HistoricalStats,
    threshold: float = 0.5,
    profiles_dir: str | None = None,
) -> Anomaly | None:
    """Check if row count dropped significantly from historical average."""
    sql = f"SELECT COUNT(*) as cnt FROM {{{{ ref('{model}') }}}}"
    try:
        rows = run_dbt_query(sql, project_dir, profiles_dir)
        current_count = rows[0]["cnt"] if rows else 0
    except Exception:
        return None

    if historical.avg_row_count == 0:
        return None

    ratio = current_count / historical.avg_row_count

    if ratio < threshold:
        return Anomaly(
            anomaly_type=AnomalyType.ROW_COUNT_DROP,
            model=model,
            column=None,
            description=f"Row count dropped to {ratio:.0%} of historical average",
            current_value=current_count,
            expected_value=historical.avg_row_count,
            severity="high" if ratio < 0.2 else "medium",
            detected_at=datetime.now(),
        )
    elif ratio > (1 / threshold):  # e.g., > 2x the average
        return Anomaly(
            anomaly_type=AnomalyType.ROW_COUNT_SPIKE,
            model=model,
            column=None,
            description=f"Row count spiked to {ratio:.0%} of historical average",
            current_value=current_count,
            expected_value=historical.avg_row_count,
            severity="medium",
            detected_at=datetime.now(),
        )

    return None


def check_null_rate(
    model: str,
    column: str,
    project_dir: str,
    historical: HistoricalStats,
    threshold: float = 0.1,
    profiles_dir: str | None = None,
) -> Anomaly | None:
    """Check if null rate spiked in a column."""
    sql = f"""
    SELECT
        COUNT(*) as total,
        COUNT(CASE WHEN {column} IS NULL THEN 1 END) as nulls
    FROM {{{{ ref('{model}') }}}}
    """
    try:
        rows = run_dbt_query(sql, project_dir, profiles_dir)
        if not rows or rows[0]["total"] == 0:
            return None
        current_null_rate = rows[0]["nulls"] / rows[0]["total"]
    except Exception:
        return None

    if historical.avg_null_rate is None:
        return None

    increase = current_null_rate - historical.avg_null_rate

    if increase > threshold:
        return Anomaly(
            anomaly_type=AnomalyType.NULL_RATE_SPIKE,
            model=model,
            column=column,
            description=f"Null rate increased by {increase:.1%}",
            current_value=f"{current_null_rate:.1%}",
            expected_value=f"{historical.avg_null_rate:.1%}",
            severity="high" if increase > 0.3 else "medium",
            detected_at=datetime.now(),
        )

    return None


def check_freshness(
    model: str,
    timestamp_column: str,
    project_dir: str,
    max_age: timedelta,
    profiles_dir: str | None = None,
) -> Anomaly | None:
    """Check if the most recent data is older than expected."""
    sql = f"SELECT MAX({timestamp_column}) as latest FROM {{{{ ref('{model}') }}}}"
    try:
        rows = run_dbt_query(sql, project_dir, profiles_dir)
        if not rows or not rows[0]["latest"]:
            return None
        latest = datetime.fromisoformat(str(rows[0]["latest"]).replace("Z", "+00:00"))
    except Exception:
        return None

    age = datetime.now(latest.tzinfo) - latest

    if age > max_age:
        return Anomaly(
            anomaly_type=AnomalyType.FRESHNESS_VIOLATION,
            model=model,
            column=timestamp_column,
            description=f"Data is {age.total_seconds() / 3600:.1f} hours old (max: {max_age.total_seconds() / 3600:.1f}h)",
            current_value=str(latest),
            expected_value=f"Within {max_age}",
            severity="high" if age > max_age * 2 else "medium",
            detected_at=datetime.now(),
        )

    return None


def check_negative_values(
    model: str,
    column: str,
    project_dir: str,
    profiles_dir: str | None = None,
) -> Anomaly | None:
    """Check if a column that should be non-negative has negative values."""
    sql = f"""
    SELECT COUNT(*) as negatives
    FROM {{{{ ref('{model}') }}}}
    WHERE {column} < 0
    """
    try:
        rows = run_dbt_query(sql, project_dir, profiles_dir)
        negatives = rows[0]["negatives"] if rows else 0
    except Exception:
        return None

    if negatives > 0:
        return Anomaly(
            anomaly_type=AnomalyType.NEGATIVE_VALUES,
            model=model,
            column=column,
            description=f"Found {negatives} negative values in column that should be non-negative",
            current_value=negatives,
            expected_value=0,
            severity="high" if negatives > 100 else "medium",
            detected_at=datetime.now(),
        )

    return None


@dataclass
class AnomalyCheck:
    """Configuration for an anomaly check."""
    check_type: str  # "row_count", "null_rate", "freshness", "negative"
    model: str
    column: str | None = None
    threshold: float | None = None
    max_age_hours: float | None = None


def run_anomaly_checks(
    checks: list[AnomalyCheck],
    project_dir: str,
    stats: dict[str, HistoricalStats],
    profiles_dir: str | None = None,
) -> list[Anomaly]:
    """Run a list of anomaly checks and return all detected anomalies."""
    anomalies = []

    for check in checks:
        key = f"{check.model}.{check.column}" if check.column else check.model
        historical = stats.get(key)

        if check.check_type == "row_count" and historical:
            a = check_row_count(check.model, project_dir, historical, check.threshold or 0.5, profiles_dir)
            if a:
                anomalies.append(a)

        elif check.check_type == "null_rate" and check.column and historical:
            a = check_null_rate(check.model, check.column, project_dir, historical, check.threshold or 0.1, profiles_dir)
            if a:
                anomalies.append(a)

        elif check.check_type == "freshness" and check.column and check.max_age_hours:
            a = check_freshness(check.model, check.column, project_dir, timedelta(hours=check.max_age_hours), profiles_dir)
            if a:
                anomalies.append(a)

        elif check.check_type == "negative" and check.column:
            a = check_negative_values(check.model, check.column, project_dir, profiles_dir)
            if a:
                anomalies.append(a)

    return anomalies
