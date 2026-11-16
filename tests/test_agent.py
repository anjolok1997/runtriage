"""Tests for the agent harness and providers."""
from __future__ import annotations

import pytest

from runtriage.harness import (
    LLMResponse,
    Trace,
    ToolCall,
    parse_final_answer,
    run_agent,
)
from runtriage.guardrails import Budget
from runtriage.knowledge import BM25Index
from runtriage.models import Confidence, Diagnosis, FailedNode, FailureType, RunContext
from runtriage.tools import Toolbox


class MockProvider:
    """Mock provider that returns a scripted sequence of responses."""

    def __init__(self, responses: list[LLMResponse]):
        self.responses = responses
        self.call_count = 0
        self.messages_received: list[list[dict]] = []

    def complete(self, messages, tools):
        self.messages_received.append(messages)
        response = self.responses[min(self.call_count, len(self.responses) - 1)]
        self.call_count += 1
        return response


@pytest.fixture
def simple_ctx():
    return RunContext(
        project_dir="/tmp/test",
        failed=[FailedNode(
            unique_id="model.test.orders",
            name="orders",
            resource_type="model",
            status="error",
            message="KeyError: 'customer_id'",
        )],
        root_failures=[FailedNode(
            unique_id="model.test.orders",
            name="orders",
            resource_type="model",
            status="error",
            message="KeyError: 'customer_id'",
        )],
    )


def test_parse_final_answer_valid():
    text = '''Here is my diagnosis:
    {"failure_type": "missing_column", "model": "orders", "column": "customer_id",
     "summary": "The customer_id column was dropped.", "evidence": ["KeyError: customer_id"],
     "suggested_fix": "Add the column back", "confidence": "high"}
    '''
    d = parse_final_answer(text)
    assert d.failure_type == FailureType.MISSING_COLUMN
    assert d.model == "orders"
    assert d.column == "customer_id"
    assert d.confidence == Confidence.HIGH


def test_parse_final_answer_invalid():
    with pytest.raises(ValueError, match="No JSON"):
        parse_final_answer("I don't know what happened")


def test_agent_loop_with_tool_calls(simple_ctx, tmp_path):
    """Test that the agent calls tools and returns a diagnosis."""
    responses = [
        # First response: call get_failure_summary
        LLMResponse(
            text=None,
            tool_calls=[ToolCall(id="1", name="get_failure_summary", arguments={})],
            input_tokens=100,
            output_tokens=50,
        ),
        # Second response: final answer
        LLMResponse(
            text='{"failure_type": "bad_payload", "model": "orders", "column": "customer_id", '
                 '"summary": "Missing customer_id field", "evidence": ["KeyError"], '
                 '"suggested_fix": "Check upstream", "confidence": "medium"}',
            tool_calls=[],
            input_tokens=200,
            output_tokens=100,
        ),
    ]
    provider = MockProvider(responses)
    toolbox = Toolbox(ctx=simple_ctx, index=BM25Index([]), budget=Budget())
    trace = Trace(tmp_path / "trace.jsonl")

    diagnosis = run_agent(toolbox, provider, trace)

    assert diagnosis.failure_type == FailureType.BAD_PAYLOAD
    assert diagnosis.model == "orders"
    assert diagnosis.source == "agent"
    assert provider.call_count == 2
    assert toolbox.budget.steps == 3  # 2 model calls + 1 tool call


def test_agent_fallback_on_budget_exceeded(simple_ctx, tmp_path):
    """Test that the agent returns a fallback diagnosis when budget is exceeded."""
    responses = [
        LLMResponse(text=None, tool_calls=[ToolCall(id="1", name="get_failure_summary", arguments={})]),
    ] * 20  # More responses than budget allows
    provider = MockProvider(responses)
    toolbox = Toolbox(ctx=simple_ctx, index=BM25Index([]), budget=Budget(max_steps=3))
    trace = Trace(tmp_path / "trace.jsonl")

    hint = Diagnosis(
        failure_type=FailureType.BAD_PAYLOAD,
        model="orders",
        column="customer_id",
        summary="KeyError",
        evidence=["KeyError: customer_id"],
        suggested_fix=None,
        confidence=Confidence.MEDIUM,
        source="rules",
        needs_agent=True,
    )
    diagnosis = run_agent(toolbox, provider, trace, hint=hint)

    assert diagnosis.confidence == Confidence.LOW
    assert "could not confirm" in diagnosis.summary.lower()


def test_agent_retry_on_invalid_json(simple_ctx, tmp_path):
    """Test that the agent retries once when JSON parsing fails."""
    responses = [
        # First: invalid response
        LLMResponse(text="I think the problem is...", tool_calls=[]),
        # Second: valid response after retry prompt
        LLMResponse(
            text='{"failure_type": "unknown", "model": "orders", "summary": "Unknown error", '
                 '"evidence": [], "confidence": "low"}',
            tool_calls=[],
        ),
    ]
    provider = MockProvider(responses)
    toolbox = Toolbox(ctx=simple_ctx, index=BM25Index([]), budget=Budget())
    trace = Trace(tmp_path / "trace.jsonl")

    diagnosis = run_agent(toolbox, provider, trace)

    assert diagnosis.failure_type == FailureType.UNKNOWN
    assert provider.call_count == 2
