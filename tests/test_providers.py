"""Model providers: any OpenAI-compatible endpoint, picked by a `provider:model` spec."""
from __future__ import annotations

import json

import httpx
import pytest

from runtriage import cli
from runtriage.providers import make_provider


def _reply(seen: list, body: dict | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=body or {
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 100}})
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_gemini_spec_posts_to_gemini_with_its_own_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g-key")
    seen: list[httpx.Request] = []
    p = make_provider("gemini:gemini-flash", client=_reply(seen))
    p.complete([{"role": "user", "content": "hi"}], [])
    [req] = seen
    assert str(req.url) == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    assert req.headers["authorization"] == "Bearer g-key"
    assert json.loads(req.content)["model"] == "gemini-flash"


def test_a_bare_model_id_still_means_groq(monkeypatch):
    """Existing settings such as RUNTRIAGE_VERIFY_MODEL=openai/gpt-oss-120b keep working."""
    monkeypatch.setenv("GROQ_API_KEY", "q-key")
    seen: list[httpx.Request] = []
    make_provider("openai/gpt-oss-120b", client=_reply(seen)).complete([], [])
    assert seen[0].url.host == "api.groq.com" and json.loads(seen[0].content)["model"] == "openai/gpt-oss-120b"


def test_ollama_needs_no_key_keeps_colons_in_the_model_and_costs_nothing(monkeypatch):
    seen: list[httpx.Request] = []
    r = make_provider("ollama:llama3.1:8b", client=_reply(seen)).complete([], [])
    assert seen[0].url.host == "localhost" and json.loads(seen[0].content)["model"] == "llama3.1:8b"
    assert "authorization" not in seen[0].headers and r.cost_usd == 0


def test_a_missing_key_names_the_variable_to_set(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        make_provider("gemini:gemini-flash")


def test_a_provider_without_a_default_model_asks_for_one(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g-key")
    with pytest.raises(ValueError, match="gemini:<model>"):
        make_provider("gemini")


def test_custom_endpoint_from_environment(monkeypatch):
    monkeypatch.setenv("RUNTRIAGE_BASE_URL", "https://llm.internal/v1/")
    monkeypatch.setenv("RUNTRIAGE_API_KEY", "c-key")
    seen: list[httpx.Request] = []
    make_provider("custom:our-model", client=_reply(seen)).complete([], [])
    assert str(seen[0].url) == "https://llm.internal/v1/chat/completions"


def test_tool_calls_without_ids_or_arguments_are_still_parsed(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g-key")
    body = {"choices": [{"message": {"content": None, "tool_calls": [
        {"type": "function", "function": {"name": "read_logs", "arguments": ""}}]}}], "usage": {}}
    r = make_provider("gemini:gemini-flash", client=_reply([], body)).complete([], [])
    [call] = r.tool_calls
    assert call.name == "read_logs" and call.arguments == {} and call.id


def test_cli_reads_the_agent_model_from_the_environment(monkeypatch):
    monkeypatch.setenv("RUNTRIAGE_MODEL", "ollama:qwen3")
    p = cli._make_provider()
    assert p.model == "qwen3" and p.base_url.startswith("http://localhost:11434")
