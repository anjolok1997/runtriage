"""Recurrence: 'seen twice before; last fixed by ...' from the project's own incident history."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from runtriage import cli, recurrence, report
from runtriage.models import Confidence, Diagnosis, FailureType

NOV_18 = datetime(2026, 11, 18, 3, 12, tzinfo=timezone.utc)
NOV_25 = datetime(2026, 11, 25, 3, 12, tzinfo=timezone.utc)


def _d(**kw):
    base = dict(failure_type=FailureType.RATE_LIMITED, model="raw_reviews", column=None, summary="rate limited",
                evidence=["HTTP 429"], suggested_fix="Retry with backoff.", confidence=Confidence.HIGH,
                source="rules", related_failures=["clean_reviews"])
    base.update(kw)
    return Diagnosis(**base)


def test_first_sighting_says_nothing_then_later_runs_count_and_date(tmp_path):
    path = tmp_path / "incidents.json"
    [first] = recurrence.annotate([_d()], path, run_id="r1", now=NOV_18)
    assert first.recurrence is None
    recurrence.annotate([_d()], path, run_id="r2", now=NOV_18)
    [third] = recurrence.annotate([_d()], path, run_id="r3", now=NOV_25)
    assert third.recurrence == "Seen 2 times before, last on 18 Nov."


def test_the_same_run_diagnosed_twice_is_counted_once(tmp_path):
    path = tmp_path / "incidents.json"
    recurrence.annotate([_d()], path, run_id="r1", now=NOV_18)
    [again] = recurrence.annotate([_d()], path, run_id="r1", now=NOV_18)
    assert again.recurrence is None


def test_a_recorded_fix_is_shown_next_time_within_five_lines(tmp_path):
    path = tmp_path / "incidents.json"
    recurrence.annotate([_d()], path, run_id="r1", now=NOV_18)
    assert recurrence.resolve(path, "Raised the vendor quota to 600 rpm", now=NOV_18) == ["rate_limited in raw_reviews"]
    [d] = recurrence.annotate([_d()], path, run_id="r2", now=NOV_25)

    lines = report.brief_lines(d)
    assert len(lines) == 5
    assert lines[3].endswith("Last time: Raised the vendor quota to 600 rpm.")
    assert lines[4] == "Also explains 1 downstream failed or skipped step(s). Seen 1 time before, last on 18 Nov."


def test_annotate_without_recording_leaves_history_untouched(tmp_path):
    path = tmp_path / "incidents.json"
    recurrence.annotate([_d()], path, run_id="r1", now=NOV_18)
    before = path.read_text()
    [d] = recurrence.annotate([_d()], path, run_id="r2", now=NOV_25, record=False)
    assert d.recurrence == "Seen 1 time before, last on 18 Nov." and path.read_text() == before


def test_resolve_with_nothing_recorded_says_so(tmp_path):
    assert recurrence.resolve(tmp_path / "none.json", "x") == []


def test_cli_records_diagnoses_and_resolve_attaches_the_fix(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    record = {"format": "runtriage/1", "source": "test", "run_id": "run-1", "steps": [
        {"id": "raw_reviews", "status": "failed", "error_type": "RateLimitError", "error": "HTTP 429", "upstream": []}]}
    (tmp_path / "run.json").write_text(json.dumps(record))
    cli.main(["diagnose", "--run", "run.json"])
    assert cli.main(["resolve", "Raised the quota"]) == 0
    assert "rate_limited in raw_reviews" in capsys.readouterr().out

    record["run_id"] = "run-2"
    (tmp_path / "run.json").write_text(json.dumps(record))
    cli.main(["diagnose", "--run", "run.json"])
    out = capsys.readouterr().out
    assert "Seen 1 time before" in out and "Last time: Raised the quota." in out
