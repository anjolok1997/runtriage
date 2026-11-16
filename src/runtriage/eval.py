"""Evaluation layer: verify agent diagnoses with a second opinion."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .harness import LLMProvider, LLMResponse
from .models import Confidence, Diagnosis
from .tools import Toolbox

VERIFIER_PROMPT = """You are a skeptical senior engineer reviewing a diagnosis of a pipeline failure.

Your job is to check whether the diagnosis is PLAUSIBLE given the evidence provided.

Rules:
1. Check if the evidence actually supports the conclusion
2. Flag if the diagnosis assumes facts not in evidence
3. Check if there's a simpler explanation
4. Verify the suggested fix matches the diagnosed problem

Respond with JSON:
{"verdict": "confirmed" | "plausible" | "doubtful" | "wrong",
 "reason": "<one sentence explaining your verdict>",
 "confidence_adjustment": "keep" | "downgrade" | "upgrade"}

Only "confirmed" if the evidence is conclusive. "plausible" if it could be right but isn't proven.
"doubtful" if the logic has gaps. "wrong" if the evidence contradicts the diagnosis.
"""


@dataclass
class VerificationResult:
    verdict: str  # confirmed, plausible, doubtful, wrong
    reason: str
    original_confidence: Confidence
    adjusted_confidence: Confidence
    cost_usd: float = 0.0


def verify_diagnosis(
    diagnosis: Diagnosis,
    toolbox: Toolbox,
    provider: LLMProvider,
) -> VerificationResult:
    """Get a second opinion on a diagnosis. Returns adjusted confidence."""
    # Build the verification prompt
    diagnosis_text = f"""
Diagnosis to verify:
- Failure type: {diagnosis.failure_type.value}
- Model/step: {diagnosis.model}
- Column: {diagnosis.column or 'N/A'}
- Summary: {diagnosis.summary}
- Evidence: {chr(10).join(f'  - {e}' for e in diagnosis.evidence)}
- Suggested fix: {diagnosis.suggested_fix or 'None provided'}
- Confidence: {diagnosis.confidence.value}
- Source: {diagnosis.source}

Context from the run:
- Failed nodes: {[f.name for f in toolbox.ctx.failed]}
- Root failures: {[f.name for f in toolbox.ctx.root_failures]}
"""

    messages = [
        {"role": "system", "content": VERIFIER_PROMPT},
        {"role": "user", "content": diagnosis_text},
    ]

    try:
        response = provider.complete(messages, tools=[])
    except Exception as e:
        return VerificationResult(
            verdict="error",
            reason=f"Verification failed: {e}",
            original_confidence=diagnosis.confidence,
            adjusted_confidence=diagnosis.confidence,
        )

    # Parse the response
    import json
    import re

    text = response.text or ""
    match = re.search(r"\{[^{}]+\}", text, re.DOTALL)
    if not match:
        return VerificationResult(
            verdict="error",
            reason="Could not parse verifier response",
            original_confidence=diagnosis.confidence,
            adjusted_confidence=diagnosis.confidence,
            cost_usd=response.cost_usd,
        )

    try:
        data = json.loads(match.group())
    except json.JSONDecodeError:
        return VerificationResult(
            verdict="error",
            reason="Invalid JSON from verifier",
            original_confidence=diagnosis.confidence,
            adjusted_confidence=diagnosis.confidence,
            cost_usd=response.cost_usd,
        )

    verdict = data.get("verdict", "plausible")
    reason = data.get("reason", "")
    adjustment = data.get("confidence_adjustment", "keep")

    # Apply confidence adjustment
    confidence_order = [Confidence.LOW, Confidence.MEDIUM, Confidence.HIGH]
    current_idx = confidence_order.index(diagnosis.confidence)

    if adjustment == "downgrade" or verdict in ("doubtful", "wrong"):
        adjusted = confidence_order[max(0, current_idx - 1)]
    elif adjustment == "upgrade" and verdict == "confirmed":
        adjusted = confidence_order[min(2, current_idx + 1)]
    else:
        adjusted = diagnosis.confidence

    return VerificationResult(
        verdict=verdict,
        reason=reason,
        original_confidence=diagnosis.confidence,
        adjusted_confidence=adjusted,
        cost_usd=response.cost_usd,
    )


def apply_verification(diagnosis: Diagnosis, result: VerificationResult) -> Diagnosis:
    """Return a new diagnosis with adjusted confidence and verification note."""
    verification_note = f" [Verified: {result.verdict} - {result.reason}]"
    return Diagnosis(
        failure_type=diagnosis.failure_type,
        model=diagnosis.model,
        column=diagnosis.column,
        summary=diagnosis.summary + verification_note if result.verdict != "confirmed" else diagnosis.summary,
        evidence=diagnosis.evidence,
        suggested_fix=diagnosis.suggested_fix,
        confidence=result.adjusted_confidence,
        source=diagnosis.source,
        needs_agent=diagnosis.needs_agent,
        related_failures=diagnosis.related_failures,
        cost_usd=diagnosis.cost_usd + result.cost_usd,
        steps=diagnosis.steps,
    )
