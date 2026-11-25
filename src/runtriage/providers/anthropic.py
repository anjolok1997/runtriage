"""Claude, through Anthropic's Messages API and official SDK (`pip install "runtriage[anthropic]"`).

Use it with an `anthropic:<model>` spec; the user always names the model. The harness keeps
conversations in OpenAI's shape, so this module converts on the way in and out, with two
rules from the Messages API: the reply's content blocks (thinking included) go back
unchanged on the next turn, and all tool results for one turn go in a single user message.
"""
from __future__ import annotations

from typing import Any

from ..harness import LLMProvider, LLMResponse, ToolCall

# USD per 1M tokens (input, output), from Anthropic's price list cached 2026-11-03.
# A model missing here is charged at the Opus rate, the most expensive in this table,
# so the dollar cap errs toward stopping early.
PRICING = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}
DEFAULT_PRICE = (4.0, 20.0)
MAX_TOKENS = 16000


def _to_anthropic(messages: list[dict[str, Any]]) -> tuple[str | None, list[dict[str, Any]]]:
    system: list[str] = []
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m["role"]
        if role == "system":
            system.append(m["content"])
        elif role == "tool":
            block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
        elif role == "assistant" and m.get("_native") is not None:
            out.append({"role": "assistant", "content": m["_native"]})
        elif role == "assistant":
            content: list[dict[str, Any]] = [{"type": "text", "text": m["content"]}] if m.get("content") else []
            content += [{"type": "tool_use", "id": tc["id"], "name": tc["function"]["name"],
                         "input": _json(tc["function"]["arguments"])} for tc in m.get("tool_calls") or []]
            out.append({"role": "assistant", "content": content})
        else:
            out.append({"role": role, "content": m["content"]})
    return ("\n\n".join(system) or None), out


def _json(arguments: Any) -> dict[str, Any]:
    import json

    return json.loads(arguments) if isinstance(arguments, str) and arguments.strip() else (arguments or {})


class AnthropicProvider(LLMProvider):
    def __init__(self, model: str, api_key: str | None = None, client: Any = None):
        self.model = model
        if client is None:
            try:
                import anthropic
            except ImportError as e:
                raise ValueError('Claude needs the anthropic package: pip install "runtriage[anthropic]"') from e
            try:
                # With no key given, the SDK reads ANTHROPIC_API_KEY or an `ant auth login` profile.
                client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
            except Exception as e:
                raise ValueError(f"Claude is not configured (set ANTHROPIC_API_KEY): {e}") from e
        self.client = client

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        system, converted = _to_anthropic(messages)
        request: dict[str, Any] = {"model": self.model, "max_tokens": MAX_TOKENS, "messages": converted}
        if system:
            request["system"] = system
        if tools:
            request["tools"] = [{"name": t["name"], "description": t["description"],
                                 "input_schema": t["parameters"]} for t in tools]
        response = self.client.messages.create(**request)

        if response.stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            raise RuntimeError(f"Claude declined the request ({getattr(details, 'category', None) or 'refusal'})")

        text = "".join(b.text for b in response.content if b.type == "text") or None
        tool_calls = [ToolCall(id=b.id, name=b.name, arguments=dict(b.input or {}))
                      for b in response.content if b.type == "tool_use"]
        price_in, price_out = PRICING.get(self.model, DEFAULT_PRICE)
        tokens_in, tokens_out = response.usage.input_tokens, response.usage.output_tokens
        return LLMResponse(text=text, tool_calls=tool_calls, input_tokens=tokens_in, output_tokens=tokens_out,
                           cost_usd=(tokens_in * price_in + tokens_out * price_out) / 1_000_000,
                           native=response.content)
