"""Turn diagnoses into output for the terminal, a ticket or pull request comment, or JSON.

Design rule: an engineer should know what to do within five seconds. The default
output is capped at five short lines per root cause; everything else is behind
--verbose (terminal) or a collapsed section (markdown).
"""
from __future__ import annotations

import json

from .models import Confidence, Diagnosis
from .redact import scrub, scrub_value

ICON = {Confidence.HIGH: "🟢", Confidence.MEDIUM: "🟡", Confidence.LOW: "🔴"}
MAX_LINE = 160


def _one_line(text: str, limit: int = MAX_LINE) -> str:
    text = scrub(" ".join(text.split()))
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _where(d: Diagnosis) -> str:
    if not d.model:
        return "unknown location"
    # Names come from the run data: keep a newline in one from starting a new line or heading.
    return _one_line(d.model + (f".{d.column}" if d.column else ""), 120)


def _short(step_id: str) -> str:
    step_id = " ".join(step_id.split())[:120]
    return step_id.split(".")[2] if step_id.count(".") >= 2 else step_id


def routing(d: Diagnosis) -> str:
    """Confidence routing: only high-confidence diagnoses come with a fix to apply."""
    if d.confidence == Confidence.HIGH and d.suggested_fix:
        return f"Fix: {d.suggested_fix}"
    if d.needs_agent:
        hint = f" Start with: {d.suggested_fix}" if d.suggested_fix else ""
        return "Symptom only, cause not confirmed." + hint
    return "Not confident enough to propose a fix: check the evidence."


def brief_lines(d: Diagnosis) -> list[str]:
    """At most five lines: verdict, summary, one piece of evidence, action, blast radius."""
    lines = [
        f"{d.failure_type.value} in {_where(d)} ({d.confidence.value} confidence, via {d.source})",
        _one_line(d.summary),
    ]
    if d.evidence:
        lines.append("Evidence: " + _one_line(d.evidence[0]))
    action = routing(d) + (f" Last time: {d.last_fix}." if d.last_fix else "")
    lines.append(_one_line(action, 220))
    # Blast radius and recurrence share the last line, so the report stays at five.
    tail = []
    if d.related_failures:
        tail.append(f"Also explains {len(d.related_failures)} downstream failed or skipped step(s).")
    if d.recurrence:
        tail.append(d.recurrence)
    if tail:
        lines.append(_one_line(" ".join(tail), 220))
    return lines[:5]


def to_text(diagnoses: list[Diagnosis], verbose: bool = False) -> str:
    if not diagnoses:
        return "No failures found in the last run."
    out = []
    for i, d in enumerate(diagnoses, 1):
        lines = brief_lines(d)
        out.append(f"[{i}] {lines[0]}")
        out += [f"    {line}" for line in lines[1:]]
        if verbose:
            out += [f"    evidence: {scrub(e)}" for e in d.evidence[1:]]
            if d.related_failures:
                out.append("    downstream: " + ", ".join(_short(r) for r in d.related_failures))
            if d.source == "agent":
                out.append(f"    cost: {d.steps} steps, ${d.cost_usd:.4f}")
    return "\n".join(out)


def _md(text: str) -> str:
    """Make text from logs, tickets or a model inert in a pull request comment.

    Logs, error messages and model answers can carry attacker-written text. In a comment posted by a
    bot it must not become a link or image, raw HTML, or an @mention that notifies someone."""
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = text.replace("[", "\\[").replace("]", "\\]")
    return text.replace("@", "@\u200b")


def _code(text: str) -> str:
    """Text for a one-line code span: a backtick inside it could end the span early."""
    return _md(text).replace("`", "'")


def to_markdown(diagnoses: list[Diagnosis]) -> str:
    if not diagnoses:
        return "### runtriage\nNo failures found in the last run."
    out = ["### runtriage diagnosis"]
    for d in diagnoses:
        lines = brief_lines(d)
        out.append(f"\n{ICON[d.confidence]} **{_md(lines[0])}**")
        out += [f"- {_md(line)}" for line in lines[1:]]
        details = [f"- `{_code(_one_line(e, 400))}`" for e in d.evidence]
        if d.related_failures:
            details.append("- downstream: " + _md(", ".join(_short(r) for r in d.related_failures)))
        if details:
            out.append("\n<details><summary>Details</summary>\n")
            out += details
            out.append("\n</details>")
    return "\n".join(out)


def to_json(diagnoses: list[Diagnosis]) -> str:
    return json.dumps([scrub_value(d.to_dict()) for d in diagnoses], indent=2)


def visible_words(diagnoses: list[Diagnosis]) -> int:
    """Words an engineer has to read before any click: the benchmark tracks this."""
    return sum(len(" ".join(brief_lines(d)).split()) for d in diagnoses)
