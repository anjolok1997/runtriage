"""Evaluation layer: a second model reviews an agent diagnosis and may lower its confidence.

The verifier sees no new evidence, so it is never allowed to raise confidence:
high confidence is what unlocks a stated fix in the report.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace

from .harness import LLMProvider
from .models import Confidence, Diagnosis, RunContext

VERIFIER_PROMPT = """You are a skeptical senior engineer reviewing a diagnosis of a pipeline failure.

Your job is to check whether the diagnosis is PLAUSIBLE given the evidence provided.

Rules:
1. Check if the evidence actually supports the conclusion
2. Flag if the diagnosis assumes facts not in evidence
3. Check if there's a simpler explanation
4. Verify the suggested fix matches the diagnosed problem

Respond with JSON:
{"verdict": "confirmed" | "plausible" | "doubtful" | "wrong",
 "reason": "<one sentence explaining your verdict>"}

Only "confirmed" if the evidence is conclusive. "plausible" if it could be right but isn't proven.
"doubtful" if the logic has gaps. "wrong" if the evidence contradicts the diagnosis.
"""

ORDER = [Confidence.LOW, Confidence.MEDIUM, Confidence.HIGH]


@dataclass
class VerificationResult:
    verdict: str  # confirmed, plausible, doubtful, wrong, or error when the verifier could not run
    reason: str
    original_confidence: Confidence
    adjusted_confidence: Confidence
    cost_usd: float = 0.0


def verify_diagnosis(diagnosis: Diagnosis, ctx: RunContext, provider: LLMProvider) -> VerificationResult:
    """Get a second opinion on a diagnosis. A verifier that cannot run changes nothing."""
    def unchanged(reason: str, cost: float = 0.0) -> VerificationResult:
        return VerificationResult("error", reason, diagnosis.confidence, diagnosis.confidence, cost)

    evidence = "\n".join(f"  - {e}" for e in diagnosis.evidence)
    user = f"""Diagnosis to verify:
- Failure type: {diagnosis.failure_type.value}
- Model/step: {diagnosis.model}
- Column: {diagnosis.column or 'N/A'}
- Summary: {diagnosis.summary}
- Evidence:
{evidence}
- Suggested fix: {diagnosis.suggested_fix or 'None provided'}
- Confidence: {diagnosis.confidence.value}

Context from the run:
- Failed steps: {[f.name for f in ctx.failed]}
- Root failures: {[f.name for f in ctx.root_failures]}
"""
    try:
        response = provider.complete(
            [{"role": "system", "content": VERIFIER_PROMPT}, {"role": "user", "content": user}], tools=[])
    except Exception as e:
        return unchanged(f"verifier could not run: {e}")

    match = re.search(r"\{[^{}]+\}", response.text or "", re.DOTALL)
    try:
        data = json.loads(match.group()) if match else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict) or data.get("verdict") not in ("confirmed", "plausible", "doubtful", "wrong"):
        return unchanged("verifier reply could not be read", response.cost_usd)

    verdict = data["verdict"]
    adjusted = diagnosis.confidence
    if verdict == "wrong":
        adjusted = Confidence.LOW
    elif verdict == "doubtful":
        adjusted = ORDER[max(0, ORDER.index(diagnosis.confidence) - 1)]
    return VerificationResult(verdict, str(data.get("reason", "")), diagnosis.confidence, adjusted, response.cost_usd)


def apply_verification(diagnosis: Diagnosis, result: VerificationResult) -> Diagnosis:
    """Apply the verdict. The note goes into the evidence list, not the five visible lines."""
    if result.verdict == "error":
        return diagnosis
    return replace(
        diagnosis,
        confidence=result.adjusted_confidence,
        evidence=diagnosis.evidence + [f"second opinion: {result.verdict} - {result.reason}"],
        cost_usd=diagnosis.cost_usd + result.cost_usd,
    )
