"""LLM client factory (Hardening Rule 5).

Returns a client implementing the ``LLMClient`` protocol that the
``BudgetAllocator`` drives. Two real providers (Anthropic Claude, Google
Gemini) over httpx — no provider SDK dependency — plus the env gate:

- ``LLM_ENABLED=false`` (default / dev): ``get_default_client()`` returns
  ``None`` so callers keep using their deterministic stub.
- ``LLM_ENABLED=true`` + a provider key: returns the matching real client.

Critically, real clients are still **only ever called through the
BudgetAllocator** (never imported by a router/service directly for a raw
call) — this module just produces the client object the allocator wraps.
"""
from __future__ import annotations

import logging
from typing import Optional

import httpx

from app.config import settings
from app.middleware.budget_allocator import LLMResponse

logger = logging.getLogger(__name__)

_ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
_GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models"

# Map our internal model aliases (MODEL_PRICES keys) → provider model ids.
_ANTHROPIC_MODELS = {
    "claude-haiku-4-5": "claude-haiku-4-5",
    "claude-sonnet-4-6": "claude-sonnet-4-6",
}
_GEMINI_MODELS = {
    "gemini-2-5-flash": "gemini-2.5-flash",
    "gemini-2-5-pro": "gemini-2.5-pro",
}


class AnthropicClient:
    """Minimal Anthropic Messages client matching the LLMClient protocol."""

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key

    async def complete(self, *, model: str, prompt: str, max_tokens: int) -> LLMResponse:
        provider_model = _ANTHROPIC_MODELS.get(model, model)
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                _ANTHROPIC_URL,
                headers={
                    "x-api-key": self._api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": provider_model,
                    "max_tokens": max_tokens,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
        resp.raise_for_status()
        data = resp.json()
        text = "".join(block.get("text", "") for block in data.get("content", []))
        usage = data.get("usage", {})
        return LLMResponse(
            text=text,
            tokens_in=int(usage.get("input_tokens", max(1, len(prompt) // 4))),
            tokens_out=int(usage.get("output_tokens", 0)),
        )


class GeminiClient:
    """Minimal Gemini generateContent client matching the LLMClient protocol."""

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key

    async def complete(self, *, model: str, prompt: str, max_tokens: int) -> LLMResponse:
        provider_model = _GEMINI_MODELS.get(model, model)
        url = f"{_GEMINI_URL}/{provider_model}:generateContent"
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                url,
                params={"key": self._api_key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"maxOutputTokens": max_tokens},
                },
            )
        resp.raise_for_status()
        data = resp.json()
        candidates = data.get("candidates", [])
        text = ""
        if candidates:
            parts = candidates[0].get("content", {}).get("parts", [])
            text = "".join(p.get("text", "") for p in parts)
        usage = data.get("usageMetadata", {})
        return LLMResponse(
            text=text,
            tokens_in=int(usage.get("promptTokenCount", max(1, len(prompt) // 4))),
            tokens_out=int(usage.get("candidatesTokenCount", 0)),
        )


def get_default_client() -> Optional[object]:
    """Return the configured real LLM client, or None to use the stub.

    Prefers Anthropic (sub-agents + judge default), falls back to Gemini.
    """
    if not settings.LLM_ENABLED:
        return None
    if settings.ANTHROPIC_API_KEY:
        return AnthropicClient(settings.ANTHROPIC_API_KEY)
    if settings.GEMINI_API_KEY:
        return GeminiClient(settings.GEMINI_API_KEY)
    logger.warning("LLM_ENABLED=true but no provider key set; falling back to stub.")
    return None
