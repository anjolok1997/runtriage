"""The Claude provider: Anthropic's own Messages API, reached with the official SDK."""
from __future__ import annotations

import importlib.util
from types import SimpleNamespace

import pytest

from runtriage.harness import LLMResponse
from runtriage.providers import make_provider

pytestmark = pytest.mark.skipif(importlib.util.find_spec("anthropic") is None, reason="anthropic not installed")


def _message(content, stop_reason="end_turn", usage=(1000, 100)):
    from anthropic.types import Message

    return Message.model_validate({
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-test", "content": content,
        "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": usage[0], "output_tokens": usage[1]}})


class FakeClient:
    """Records each request and answers with the next scripted Message."""

    def __init__(self, *replies):
        self.requests: list[dict] = []
        self.replies = list(replies)
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.requests.append(kwargs)
        return self.replies.pop(0)


TOOLS = [{"name": "read_logs", "description": "Read logs", "parameters": {"type": "object", "properties": {}}}]


def test_the_user_must_name_the_claude_model():
    with pytest.raises(ValueError, match="anthropic:<model>"):
        make_provider("anthropic", client=FakeClient())


def test_request_uses_anthropic_shapes_and_the_named_model():
    client = FakeClient(_message([{"type": "text", "text": "done"}]))
    p = make_provider("anthropic:claude-sonnet-5-5", client=client)
    r = p.complete([{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}], TOOLS)

    [req] = client.requests
    assert req["model"] == "claude-sonnet-5-5" and req["system"] == "be brief"
    assert req["messages"] == [{"role": "user", "content": "hi"}]
    assert req["tools"] == [{"name": "read_logs", "description": "Read logs",
                             "input_schema": {"type": "object", "properties": {}}}]
    assert "temperature" not in req  # rejected by current API versions
    assert r.text == "done" and r.input_tokens == 1000 and r.output_tokens == 100
    assert r.cost_usd == pytest.approx((1000 * 2 + 100 * 10) / 1_000_000)


def test_tool_calls_round_trip_with_thinking_blocks_passed_back_unchanged():
    first = _message([{"type": "thinking", "thinking": "", "signature": "sig"},
                      {"type": "tool_use", "id": "tu_1", "name": "read_logs", "input": {}},
                      {"type": "tool_use", "id": "tu_2", "name": "read_logs", "input": {"n": 5}}], "tool_use")
    client = FakeClient(first, _message([{"type": "text", "text": "{}"}]))
    p = make_provider("anthropic:claude-opus-5-5", client=client)
    r = p.complete([{"role": "user", "content": "go"}], TOOLS)
    assert [tc.id for tc in r.tool_calls] == ["tu_1", "tu_2"] and r.tool_calls[1].arguments == {"n": 5}

    # What the harness appends after running both tools
    history = [{"role": "user", "content": "go"},
               {"role": "assistant", "content": None, "tool_calls": [], "_native": r.native},
               {"role": "tool", "tool_call_id": "tu_1", "content": "log A"},
               {"role": "tool", "tool_call_id": "tu_2", "content": "log B"}]
    p.complete(history, TOOLS)
    sent = client.requests[1]["messages"]
    assert sent[1] == {"role": "assistant", "content": first.content}  # thinking block included, untouched
    assert sent[2] == {"role": "user", "content": [  # both results in ONE user message
        {"type": "tool_result", "tool_use_id": "tu_1", "content": "log A"},
        {"type": "tool_result", "tool_use_id": "tu_2", "content": "log B"}]}


def test_a_refusal_is_an_error_not_an_empty_answer():
    client = FakeClient(_message([], "refusal"))
    with pytest.raises(RuntimeError, match="declined"):
        make_provider("anthropic:claude-opus-5-5", client=client).complete([{"role": "user", "content": "x"}], [])


def test_openai_compatible_providers_do_not_send_the_native_copy(monkeypatch):
    import httpx
    import json

    seen = []
    monkeypatch.setenv("GROQ_API_KEY", "k")
    client = httpx.Client(transport=httpx.MockTransport(lambda req: seen.append(req) or httpx.Response(
        200, json={"choices": [{"message": {"content": "ok"}}], "usage": {}})))
    make_provider("groq:x", client=client).complete(
        [{"role": "assistant", "content": "a", "_native": object()}], [])
    assert json.loads(seen[0].content)["messages"] == [{"role": "assistant", "content": "a"}]


def test_harness_keeps_the_native_reply_for_the_next_turn():
    """run_agent must store LLMResponse.native on the assistant message it appends."""
    from runtriage.harness import Trace, run_agent
    from runtriage.guardrails import Budget
    from runtriage.knowledge import BM25Index
    from runtriage.models import RunContext
    from runtriage.tools import Toolbox
    from runtriage.harness import ToolCall

    class Scripted:
        def __init__(self):
            self.seen = []

        def complete(self, messages, tools):
            self.seen.append([dict(m) for m in messages])
            if len(self.seen) == 1:
                return LLMResponse(None, [ToolCall("c1", "get_failure_summary", {})], native=["NATIVE"])
            return LLMResponse('{"failure_type": "unknown", "summary": "s"}', [])

    import tempfile
    provider = Scripted()
    ctx = RunContext(project_dir=".")
    with tempfile.TemporaryDirectory() as d:
        run_agent(Toolbox(ctx=ctx, index=BM25Index([]), budget=Budget()), provider, Trace(f"{d}/t.jsonl"))
    assistant = [m for m in provider.seen[1] if m["role"] == "assistant"]
    assert assistant[0]["_native"] == ["NATIVE"]
