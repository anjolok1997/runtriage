"""Turn diagnoses into output for the terminal, a pull request comment or JSON."""
from __future__ import annotations

import json

from .models import Confidence, Diagnosis

ICON = {Confidence.HIGH: "🟢", Confidence.MEDIUM: "🟡", Confidence.LOW: "🔴"}


def routing(d: Diagnosis) -> str:
    """Confidence routing: only high-confidence diagnoses come with a fix to apply."""
    if d.confidence == Confidence.HIGH and d.suggested_fix:
        return "Fix proposed: review and apply."
    if d.needs_agent:
        return "Symptom only: the root cause needs investigation (run with an LLM key, or check manually)."
    return "Not confident enough to propose a fix: a human should check the evidence."


def to_text(diagnoses: list[Diagnosis]) -> str:
    if not diagnoses:
        return "No failures found in the last dbt run."
    out = []
    for i, d in enumerate(diagnoses, 1):
        where = d.model + (f".{d.column}" if d.column else "") if d.model else "unknown location"
        out.append(f"[{i}] {d.failure_type.value} in {where}  (confidence: {d.confidence.value}, via {d.source})")
        out.append(f"    {d.summary}")
        for e in d.evidence:
            out.append(f"    evidence: {e}")
        if d.suggested_fix:
            out.append(f"    fix: {d.suggested_fix}")
        if d.related_failures:
            names = [r.split(".")[2] if r.count(".") >= 2 else r for r in d.related_failures]
            out.append(f"    also explains {len(names)} downstream failed or skipped node(s): {', '.join(names[:8])}"
                       + (" ..." if len(names) > 8 else ""))
        out.append(f"    -> {routing(d)}")
        if d.source == "agent":
            out.append(f"    cost: {d.steps} steps, ${d.cost_usd:.4f}")
    return "\n".join(out)


def to_markdown(diagnoses: list[Diagnosis]) -> str:
    if not diagnoses:
        return "### dbtriage\nNo failures found in the last dbt run."
    out = ["### dbtriage diagnosis"]
    for d in diagnoses:
        where = f"`{d.model}`" + (f" column `{d.column}`" if d.column else "") if d.model else "unknown location"
        out.append(f"\n{ICON[d.confidence]} **{d.failure_type.value}** in {where} "
                   f"(confidence: {d.confidence.value}, via {d.source})\n")
        out.append(d.summary)
        if d.evidence:
            out.append("\n<details><summary>Evidence</summary>\n")
            out += [f"- `{e[:300]}`" for e in d.evidence]
            out.append("\n</details>")
        if d.suggested_fix:
            out.append(f"\n**Suggested fix:** {d.suggested_fix}")
        if d.related_failures:
            out.append(f"\nAlso explains {len(d.related_failures)} downstream failed or skipped node(s).")
        out.append(f"\n_{routing(d)}_")
    return "\n".join(out)


def to_json(diagnoses: list[Diagnosis]) -> str:
    return json.dumps([d.to_dict() for d in diagnoses], indent=2)
