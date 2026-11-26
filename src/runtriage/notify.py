"""Slack alerts: one message per run, one section per root cause, the same five lines.

Posts to a Slack incoming webhook (SLACK_WEBHOOK_URL). A failed post is reported, never
raised: an alerting problem must not hide the diagnosis or change the exit code.
"""
from __future__ import annotations

from typing import Any

import httpx

from .models import Diagnosis
from .report import brief_lines

MAX_CAUSES = 10  # Slack allows 50 blocks; ten causes keep the message readable


def _escape(text: str) -> str:
    """Slack mrkdwn treats &, < and > as control characters."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_payload(diagnoses: list[Diagnosis], run_id: str | None = None, source: str | None = None) -> dict[str, Any]:
    n = len(diagnoses)
    run = f"run {run_id}" if run_id else "a run"
    origin = f" ({source})" if source else ""
    causes = "1 root cause" if n == 1 else f"{n} root causes"
    headline = f"runtriage: {run}{origin} failed with {causes}."
    blocks: list[dict[str, Any]] = [{"type": "section", "text": {"type": "mrkdwn", "text": _escape(headline)}}]
    for d in diagnoses[:MAX_CAUSES]:
        first, *rest = [_escape(line) for line in brief_lines(d)]
        blocks.append({"type": "divider"})
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "\n".join([f"*{first}*", *rest])[:3000]}})
    if n > MAX_CAUSES:
        more = n - MAX_CAUSES
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": (
            f"+{more} more root cause{'s' if more > 1 else ''}: run runtriage diagnose for all.")}]})
    return {"text": headline, "blocks": blocks}


def post_slack(payload: dict[str, Any], url: str, client: httpx.Client | None = None) -> str | None:
    """Send the message. Returns None on success, or why it failed."""
    try:
        resp = (client or httpx.Client(timeout=15.0)).post(url, json=payload)
    except httpx.HTTPError as e:
        return f"could not reach Slack: {e}"
    if resp.status_code != 200:
        return f"Slack returned {resp.status_code}: {resp.text[:200]}"
    return None
