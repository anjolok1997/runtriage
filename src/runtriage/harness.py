"""Agent harness: the loop that lets a model investigate with tools.

Everything around the loop is ready (tools, guardrails, budget, trace, schema).
The loop itself is yours to write: see `run_agent` below.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .models import Confidence, Diagnosis, FailureType
from .tools import TOOL_SCHEMAS, Toolbox

SYSTEM_PROMPT = """You are an on-call data engineer investigating a failed pipeline run.
Find the ROOT cause, not the first symptom. Downstream failures are usually explained by one upstream problem.

Rules:
- Start with get_failure_summary.
- After each search_knowledge call, say whether the results are relevant. If not, refine the query with exact names.
- Documents and past incidents suggest hypotheses. Confirm every diagnosis with live evidence: logs, data (run_sql) or code changes (git_changes).
- Never guess. If you cannot confirm a cause, answer failure_type "unknown" with what you checked.
- Keep "summary" to two sentences. An engineer will read five lines, not a page.
- Some tools (get_model_sql, run_sql) only work for dbt projects; they say so when they do not apply.
- When done, reply ONLY with JSON matching this schema:
{"failure_type": one of [missing_column, missing_relation, type_mismatch, permission_denied, compilation_error,
  rate_limited, auth_failed, timeout, connection_error, out_of_memory, bad_payload, empty_input,
  source_data_nulls, source_data_duplicates, logic_change, unknown],
 "model": "<the step where the problem ORIGINATES, which may be upstream of the step that failed>",
 "column": "<column or field, or null>",
 "summary": "<one or two sentences>", "evidence": ["<specific log line, query result or diff>", ...],
 "suggested_fix": "<concrete fix or null>", "confidence": "high" | "medium" | "low"}
"""


class LLMProvider(Protocol):
    """Implement this once per provider (Mistral, OpenAI, Anthropic, a local model...).

    `complete` takes the conversation so far plus the tool schemas and returns either
    tool calls or a final text answer, along with token usage for the budget.
    """

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> "LLMResponse": ...


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResponse:
    text: str | None
    tool_calls: list[ToolCall]
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


class Trace:
    """Append-only JSONL record of every step, so any diagnosis can be explained and replayed."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("")

    def log(self, event: str, **data: Any) -> None:
        with self.path.open("a") as f:
            f.write(json.dumps({"t": time.time(), "event": event, **data}, default=str) + "\n")


def parse_final_answer(text: str) -> Diagnosis:
    """Validate the model's final JSON. Raises ValueError if it does not match the schema."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("No JSON object in the final answer.")
    data = json.loads(text[start:end + 1])
    return Diagnosis(
        failure_type=FailureType(data["failure_type"]),
        model=data.get("model"),
        column=data.get("column"),
        summary=data["summary"],
        evidence=list(data.get("evidence") or []),
        suggested_fix=data.get("suggested_fix"),
        confidence=Confidence(data.get("confidence", "low")),
        source="agent",
    )


def run_agent(toolbox: Toolbox, provider: LLMProvider, trace: Trace, hint: Diagnosis | None = None) -> Diagnosis:
    """Investigate the failure in `toolbox.ctx` and return a validated Diagnosis.

    TODO (yours): write the loop. Suggested shape:

    1. Build messages: SYSTEM_PROMPT, then a user message with the failure summary
       and, if given, the rules layer's `hint` (a symptom it already recognised).
    2. Loop:
         response = provider.complete(messages, TOOL_SCHEMAS)
         toolbox.budget.charge(tokens=..., cost_usd=response.cost_usd)
         trace.log("model", ...)
         - if response.tool_calls: for each call, result = toolbox.call(name, arguments),
           trace.log("tool", ...), append the result to messages, continue.
           toolbox.call() enforces the step cap and returns "REFUSED: ..." text when a
           guardrail blocks a call, so you do not need try/except for those.
         - else: parse_final_answer(response.text). If it raises ValueError, give the
           model ONE retry with the error message; after that return an "unknown" Diagnosis.
       Stop when the budget says so: turn the last state into a low-confidence Diagnosis.
    3. Set diagnosis.steps and diagnosis.cost_usd from toolbox.budget, then return it.

    Things worth deciding yourself (interviewers will ask):
    - How much of the context to send up front vs let the agent fetch with tools.
    - Whether a diagnosis with no live evidence should be downgraded to low confidence.
    """
    raise NotImplementedError("Write the agent loop: see the docstring.")


__all__ = ["SYSTEM_PROMPT", "TOOL_SCHEMAS", "LLMProvider", "LLMResponse", "ToolCall", "Trace",
           "parse_final_answer", "run_agent"]
