"""Tests for the agent harness and providers."""
from __future__ import annotations

import subprocess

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
    assert toolbox.budget.steps == 1  # steps count tool calls, as toolbox.call() enforces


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

    # Running out of budget is not evidence against the rules result: it comes back unchanged.
    assert (diagnosis.source, diagnosis.confidence, diagnosis.summary) == ("rules", Confidence.MEDIUM, "KeyError")
    assert diagnosis.needs_agent and diagnosis.steps == 3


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


def test_final_answer_missing_a_required_field_is_a_value_error():
    with pytest.raises(ValueError, match="summary"):
        parse_final_answer('{"failure_type": "unknown"}')
    with pytest.raises(ValueError):
        parse_final_answer('["not", "an", "object"] {}')


def test_model_gets_one_turn_to_answer_after_the_step_cap(simple_ctx, tmp_path):
    """When tools are refused for budget, the model is told to report, so it must get the chance."""
    call = LLMResponse(text=None, tool_calls=[ToolCall(id="1", name="get_failure_summary", arguments={})])
    final = LLMResponse(text='{"failure_type": "unknown", "model": "orders", "summary": "Ran out of budget.", '
                             '"evidence": [], "confidence": "low"}', tool_calls=[])
    provider = MockProvider([call, call, call, final])
    toolbox = Toolbox(ctx=simple_ctx, index=BM25Index([]), budget=Budget(max_steps=2))

    diagnosis = run_agent(toolbox, provider, Trace(tmp_path / "trace.jsonl"))

    assert diagnosis.summary == "Ran out of budget."
    assert "REFUSED" in provider.messages_received[-1][-1]["content"]


def test_verification_can_lower_confidence_but_never_raise_it():
    from runtriage.eval import apply_verification, verify_diagnosis

    def diagnosis(confidence):
        return Diagnosis(FailureType.BAD_PAYLOAD, "orders", None, "Short summary.", ["KeyError"], "Do X.",
                         confidence, "agent")

    def verdict(text):
        return MockProvider([LLMResponse(text=text, tool_calls=[])])

    ctx = RunContext(project_dir=".")
    d = diagnosis(Confidence.MEDIUM)
    up = verify_diagnosis(d, ctx, verdict('{"verdict": "confirmed", "reason": "ok", "confidence_adjustment": "upgrade"}'))
    assert apply_verification(d, up).confidence == Confidence.MEDIUM

    d = diagnosis(Confidence.HIGH)
    wrong = apply_verification(d, verify_diagnosis(d, ctx, verdict('{"verdict": "wrong", "reason": "contradicted"}')))
    assert wrong.confidence == Confidence.LOW
    assert wrong.summary == "Short summary."  # the five visible lines are not spent on the verifier
    assert any("contradicted" in e for e in wrong.evidence)

    class Broken:
        def complete(self, messages, tools):
            raise RuntimeError("model not found")

    failed = verify_diagnosis(d, ctx, Broken())
    assert apply_verification(d, failed) == d


@pytest.mark.parametrize("error, snippet", [
    (subprocess.TimeoutExpired(["dbt", "show"], 120), "timed out"),
    (RuntimeError("dbt exploded"), "RuntimeError: dbt exploded"),
])
def test_agent_continues_after_a_tool_failure(simple_ctx, tmp_path, monkeypatch, error, snippet):
    """A tool timeout or unexpected error is text for the model, not a crashed loop."""
    def boom(*args, **kwargs):
        raise error

    monkeypatch.setattr("runtriage.tools.subprocess.run", boom)
    provider = MockProvider([
        LLMResponse(text=None, tool_calls=[ToolCall(id="1", name="run_sql", arguments={"sql": "select 1"})]),
        LLMResponse(
            text='{"failure_type": "unknown", "model": "orders", "summary": "The query did not finish.", '
                 '"evidence": ["tool error"], "confidence": "low"}',
            tool_calls=[],
        ),
    ])
    toolbox = Toolbox(ctx=simple_ctx, index=BM25Index([]), budget=Budget())
    diagnosis = run_agent(toolbox, provider, Trace(tmp_path / "trace.jsonl"))

    assert diagnosis.summary == "The query did not finish."
    assert provider.call_count == 2
    tool_msg = provider.messages_received[1][-1]
    assert tool_msg["role"] == "tool" and snippet in tool_msg["content"]


def test_model_outage_keeps_the_rules_result(simple_ctx, tmp_path):
    class Down:
        def complete(self, messages, tools):
            raise RuntimeError("503 from provider")

    hint = Diagnosis(FailureType.BAD_PAYLOAD, "orders", "customer_id", "KeyError", ["KeyError: customer_id"],
                     "Check upstream.", Confidence.MEDIUM, "rules", needs_agent=True, related_failures=["x"])
    toolbox = Toolbox(ctx=simple_ctx, index=BM25Index([]), budget=Budget())
    assert run_agent(toolbox, Down(), Trace(tmp_path / "trace.jsonl"), hint=hint) == hint


def test_groq_provider_request_and_response_shapes():
    import json
    import httpx
    from runtriage.providers.groq import GroqProvider
    from runtriage.tools import TOOL_SCHEMAS

    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={
            "choices": [{"message": {"content": None, "tool_calls": [{
                "id": "c1", "type": "function",
                "function": {"name": "get_lineage", "arguments": '{"model": "orders"}'}}]}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 500}})

    provider = GroqProvider(api_key="k", client=httpx.Client(transport=httpx.MockTransport(handler)))
    response = provider.complete([{"role": "user", "content": "hi"}], TOOL_SCHEMAS)
    assert response.tool_calls == [ToolCall("c1", "get_lineage", {"model": "orders"})]
    assert (response.input_tokens, response.output_tokens) == (1000, 500) and response.cost_usd > 0
    assert sent[0]["tools"][0] == {"type": "function", "function": TOOL_SCHEMAS[0]}

    provider.complete([{"role": "user", "content": "hi"}], [])
    assert "tools" not in sent[1]
