"""Groq, the default provider. Kept as a named class for existing callers; see openai_compat."""
from __future__ import annotations

import httpx

from .openai_compat import ENDPOINTS, OpenAICompatProvider, make_provider

DEFAULT_MODEL = "groq:llama-3.3-70b-versatile"
# A different model family for the second opinion, so it does not share the agent's mistakes.
# Pointing it at another company's model (e.g. gemini:<model>) is more independent still.
DEFAULT_VERIFY_MODEL = "groq:openai/gpt-oss-120b"


class GroqProvider(OpenAICompatProvider):
    def __init__(self, model: str = ENDPOINTS["groq"].default_model, api_key: str | None = None,
                 client: httpx.Client | None = None):
        p = make_provider(f"groq:{model}", api_key=api_key, client=client)
        super().__init__(p.provider, p.model, p.base_url, p.api_key, p.price, p.client)
