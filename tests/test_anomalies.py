"""Data anomaly checks: measured against the project's own recorded history."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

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
    assert history == {"row_count:orders": [1000, 1000, 1000]}

    [a], errors = run_anomaly_checks(check, fake_query({"orders": [200]}), history)
    assert errors == [] and a.model == "orders" and "20%" in a.description
    assert history["row_count:orders"] == [1000, 1000, 1000]  # the bad value is not the new normal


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
    assert json.loads((tmp_path / ".runtriage" / "history.json").read_text()) == {"row_count:orders": [1000] * 3}
