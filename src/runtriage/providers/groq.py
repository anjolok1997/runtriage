"""Groq provider: fast inference for Llama and Mixtral models."""
from __future__ import annotations

import json
import os
from typing import Any

import httpx

from ..harness import LLMProvider, LLMResponse, ToolCall

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_MODEL = "llama-3.3-70b-versatile"
# A different model family for the second opinion, so it does not share the agent's mistakes.
DEFAULT_VERIFY_MODEL = "openai/gpt-oss-120b"

# Groq pricing per 1M tokens (as of late 2024)
PRICING = {
    "llama-3.3-70b-versatile": {"input": 0.59, "output": 0.79},
    "llama-3.1-70b-versatile": {"input": 0.59, "output": 0.79},
    "llama-3.1-8b-instant": {"input": 0.05, "output": 0.08},
    "mixtral-8x7b-32768": {"input": 0.24, "output": 0.24},
}


class GroqProvider(LLMProvider):
    """Groq API provider with tool calling support."""

    def __init__(self, model: str = DEFAULT_MODEL, api_key: str | None = None,
                 client: httpx.Client | None = None):
        self.model = model
        self.api_key = api_key or os.environ.get("GROQ_API_KEY")
        if not self.api_key:
            raise ValueError("GROQ_API_KEY environment variable is required")
        self.client = client or httpx.Client(timeout=120.0)

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LLMResponse:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        # Convert tool schemas to OpenAI function format
        functions = [
            {"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["parameters"]}}
            for t in tools
        ]
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.1,
            "max_tokens": 4096,
        }
        if functions:
            payload["tools"] = functions
            payload["tool_choice"] = "auto"

        resp = self.client.post(GROQ_API_URL, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()

        choice = data["choices"][0]
        message = choice["message"]
        usage = data.get("usage", {})
        input_tokens = usage.get("prompt_tokens", 0)
        output_tokens = usage.get("completion_tokens", 0)

        # Calculate cost
        prices = PRICING.get(self.model, {"input": 0.59, "output": 0.79})
        cost_usd = (input_tokens * prices["input"] + output_tokens * prices["output"]) / 1_000_000

        tool_calls = []
        if message.get("tool_calls"):
            for tc in message["tool_calls"]:
                args = tc["function"]["arguments"]
                tool_calls.append(ToolCall(
                    id=tc["id"],
                    name=tc["function"]["name"],
                    arguments=json.loads(args) if isinstance(args, str) else args,
                ))

        return LLMResponse(
            text=message.get("content"),
            tool_calls=tool_calls,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd,
        )
