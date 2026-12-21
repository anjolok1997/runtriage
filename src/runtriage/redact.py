"""Remove credentials from text before it is shown, saved or sent to a model.

Logs, diffs and error messages sometimes contain a connection string or a token. runtriage
shows that text in reports, pull request comments and Slack, saves it in traces, and sends
it to a model provider, so it is scrubbed at each of those exits. The patterns cover the
common shapes only: this is a safety net, not a guarantee. Keep secrets out of logs.
"""
from __future__ import annotations

import re

MASK = "[redacted]"

PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # user:password@host in any URL or connection string
    (re.compile(r"(?<=://)[^/\s:@'\"]+:[^/\s@'\"]+@"), "***@"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{12,}"), r"\1 " + MASK),
    (re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/_-]+"), "https://hooks.slack.com/services/" + MASK),
    # well-known token shapes: Groq, Anthropic, OpenAI, GitHub, Slack, Linear, Notion
    (re.compile(r"\b(?:gsk_|sk-ant-|sk-|ghp_|gho_|ghu_|ghs_|ghr_|github_pat_|xox[abprs]-|lin_api_|secret_)"
                r"[A-Za-z0-9_-]{16,}"), MASK),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), MASK),
    (re.compile(r"(?i)\b(password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token)=[^\s&'\",;]{4,}"),
     r"\1=" + MASK),
)


def scrub(text: str) -> str:
    for pattern, replacement in PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def scrub_value(value):
    """`scrub` applied to every string inside a JSON-like value."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, list):
        return [scrub_value(v) for v in value]
    if isinstance(value, dict):
        return {k: scrub_value(v) for k, v in value.items()}
    return value
