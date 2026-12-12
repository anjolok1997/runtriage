"""Any OpenAI-compatible chat completions endpoint: Groq, Gemini, Ollama, OpenRouter or your own.

Pick one with a `provider:model` spec, e.g. `groq:llama-3.3-70b-versatile`,
`gemini:<model>`, `ollama:llama3.1:8b`, `openrouter:<vendor>/<model>`, or `custom:<model>`
with RUNTRIAGE_BASE_URL (and RUNTRIAGE_API_KEY if it needs one). A spec without a known
provider prefix is a Groq model id, so older settings keep working.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

import httpx

from ..harness import LLMProvider, LLMResponse, ToolCall
from ..retry import send
from ..tools import MALFORMED


@dataclass(frozen=True)
class Endpoint:
    base_url: str | None  # None: read RUNTRIAGE_BASE_URL
    key_env: str | None  # None: no key needed
    default_model: str | None = None
    # Fallback USD per 1M tokens for models missing from PRICING. Only feeds the dollar cap.
    default_price: tuple[float, float] = (1.0, 4.0)


ENDPOINTS = {
    "groq": Endpoint("https://api.groq.com/openai/v1", "GROQ_API_KEY", "llama-3.3-70b-versatile", (0.59, 0.79)),
    "gemini": Endpoint("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "ollama": Endpoint("http://localhost:11434/v1", None, default_price=(0.0, 0.0)),
    "openrouter": Endpoint("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "custom": Endpoint(None, "RUNTRIAGE_API_KEY"),
}

# USD per 1M tokens, from Groq's late-2024 price list and not re-checked since.
# Anything missing uses the endpoint's default_price, so the dollar cap is an estimate.
PRICING = {
    "llama-3.3-70b-versatile": (0.59, 0.79),
    "llama-3.1-8b-instant": (0.05, 0.08),
}


def parse_spec(spec: str) -> tuple[str, str | None]:
    """'gemini:x' -> ('gemini', 'x'); 'ollama:llama3.1:8b' keeps the model's colon; 'x' -> ('groq', 'x')."""
    prefix, sep, rest = spec.partition(":")
    if prefix in ENDPOINTS or prefix == "anthropic":
        return prefix, rest or None
    return "groq", spec


class OpenAICompatProvider(LLMProvider):
    def __init__(self, provider: str, model: str, base_url: str, api_key: str | None,
                 price: tuple[float, float], client: httpx.Client | None = None):
        self.provider, self.model, self.api_key, self.price = provider, model, api_key, price
        self.base_url = base_url.rstrip("/")
        # Hosted calls stay at 120s. A local CPU model can exceed that on one completion;
        # RUNTRIAGE_HTTP_TIMEOUT raises the ceiling without changing the request.
        timeout = float(os.environ.get("RUNTRIAGE_HTTP_TIMEOUT", "120"))
        self.client = client or httpx.Client(timeout=timeout)

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        # Keys starting with "_" are runtriage's own (e.g. another provider's "_native" copy).
        messages = [{k: v for k, v in m.items() if not k.startswith("_")} for m in messages]
        payload: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": 0.1, "max_tokens": 4096}
        if tools:
            payload["tools"] = [{"type": "function", "function": {
                "name": t["name"], "description": t["description"], "parameters": t["parameters"]}} for t in tools]
            payload["tool_choice"] = "auto"

        resp = send(self.client, "post", f"{self.base_url}/chat/completions", headers=headers, json=payload)
        resp.raise_for_status()
        try:
            data = resp.json()
            message = data["choices"][0]["message"]
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise RuntimeError(f"{self.provider} returned an unexpected reply: {resp.text[:200]!r}") from e
        usage = data.get("usage") or {}
        input_tokens = usage.get("prompt_tokens", 0)
        output_tokens = usage.get("completion_tokens", 0)
        price_in, price_out = PRICING.get(self.model, self.price)

        tool_calls = []
        for i, tc in enumerate(message.get("tool_calls") or []):
            args = tc["function"].get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args) if args.strip() else {}
                except json.JSONDecodeError:
                    args = {MALFORMED: args}  # the tool call tells the model; one bad call is not fatal
            if not isinstance(args, dict):
                args = {MALFORMED: str(args)}
            tool_calls.append(ToolCall(id=tc.get("id") or f"call_{i}", name=tc["function"]["name"],
                                       arguments=args))

        return LLMResponse(
            text=message.get("content"),
            tool_calls=tool_calls,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=(input_tokens * price_in + output_tokens * price_out) / 1_000_000,
        )


def make_provider(spec: str, api_key: str | None = None, client: Any = None) -> LLMProvider:
    provider, model = parse_spec(spec)
    if provider == "anthropic":  # not OpenAI-compatible: its own Messages API and SDK
        if not model:
            raise ValueError("anthropic has no default model; use anthropic:<model>")
        from .anthropic import AnthropicProvider

        return AnthropicProvider(model, api_key=api_key, client=client)
    ep = ENDPOINTS[provider]
    model = model or ep.default_model
    if not model:
        raise ValueError(f"{provider} has no default model; use {provider}:<model>")
    base_url = ep.base_url or os.environ.get("RUNTRIAGE_BASE_URL")
    if not base_url:
        raise ValueError("custom provider needs RUNTRIAGE_BASE_URL")
    if ep.key_env:
        api_key = api_key or os.environ.get(ep.key_env)
        if not api_key and provider != "custom":
            raise ValueError(f"{ep.key_env} environment variable is required for {provider}")
    return OpenAICompatProvider(provider, model, base_url, api_key, ep.default_price, client)
