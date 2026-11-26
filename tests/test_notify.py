"""Slack alerts: one message per run, one section per root cause, the same five lines."""
from __future__ import annotations

import json

import httpx

from runtriage import cli, notify
from runtriage.models import Confidence, Diagnosis, FailureType


def _d(model="raw_reviews", summary="`raw_reviews` failed: rate limited.", **kw):
    return Diagnosis(FailureType.RATE_LIMITED, model, None, summary, ["HTTP 429"], "Retry with backoff.",
                     Confidence.HIGH, "rules", related_failures=["clean_reviews"], **kw)


def _client(seen, status=200):
    return httpx.Client(transport=httpx.MockTransport(
        lambda req: seen.append(req) or httpx.Response(status, text="ok" if status == 200 else "no_service")))


def test_payload_has_a_headline_and_one_section_per_root_cause():
    payload = notify.slack_payload([_d(), _d(model="orders")], run_id="71c657e1", source="dagster")
    assert payload["text"] == "runtriage: run 71c657e1 (dagster) failed with 2 root causes."
    sections = [b for b in payload["blocks"] if b["type"] == "section"]
    assert len(sections) == 3  # headline + one per root cause
    body = sections[1]["text"]["text"]
    assert body.startswith("*rate_limited in raw_reviews (high confidence, via rules)*")
    assert "Fix: Retry with backoff." in body and "Also explains 1 downstream" in body


def test_slack_control_characters_are_escaped():
    payload = notify.slack_payload([_d(summary="a <b> & c")])
    text = json.dumps(payload)
    assert "a &lt;b&gt; &amp; c" in text and "<b>" not in text


def test_many_root_causes_are_capped_with_a_count():
    payload = notify.slack_payload([_d(model=f"m{i}") for i in range(15)])
    sections = [b for b in payload["blocks"] if b["type"] == "section"]
    assert len(sections) == 1 + notify.MAX_CAUSES
    assert payload["blocks"][-1]["elements"][0]["text"] == "+5 more root causes: run runtriage diagnose for all."


def test_post_sends_json_to_the_webhook():
    seen = []
    assert notify.post_slack({"text": "hi"}, "https://hooks.slack.com/services/T/B/X", client=_client(seen)) is None
    [req] = seen
    assert str(req.url) == "https://hooks.slack.com/services/T/B/X" and json.loads(req.content) == {"text": "hi"}


def test_a_failed_post_returns_the_reason_instead_of_raising():
    err = notify.post_slack({"text": "hi"}, "https://hooks.slack.com/x", client=_client([], status=404))
    assert "404" in err and "no_service" in err


def test_cli_posts_only_when_asked_and_configured(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "run.json").write_text(json.dumps({"format": "runtriage/1", "source": "test", "run_id": "r1", "steps": [
        {"id": "raw_reviews", "status": "failed", "error_type": "RateLimitError", "error": "HTTP 429", "upstream": []}]}))
    posted = []
    monkeypatch.setattr(notify, "post_slack", lambda payload, url, client=None: posted.append((payload, url)))

    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    cli.main(["diagnose", "--run", "run.json", "--no-record", "--slack"])
    assert posted == [] and "SLACK_WEBHOOK_URL" in capsys.readouterr().err

    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.com/x")
    cli.main(["diagnose", "--run", "run.json", "--no-record"])
    assert posted == []  # configured but not asked
    cli.main(["diagnose", "--run", "run.json", "--no-record", "--slack"])
    assert len(posted) == 1 and posted[0][1] == "https://hooks.slack.com/x"
