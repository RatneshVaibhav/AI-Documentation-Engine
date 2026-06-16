"""LLM client — an OpenAI-compatible abstraction over a pool of providers.

The rest of the app talks to this module rather than to any provider directly.
A *provider pool* (Groq, OpenRouter, …) lets bulk documentation generation
spread its batches across several independent rate-limit buckets in parallel,
while chat and drafting use the primary provider with cross-provider fallback.
Every provider is assumed OpenAI-compatible (`/chat/completions`).
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

import httpx

from app.core.config import settings
from app.core.exceptions import AIServiceError
from app.core.logging import get_logger

logger = get_logger("docengine.ai")

_TIMEOUT = httpx.Timeout(120.0, connect=10.0)

# Free tiers are aggressively rate-limited (HTTP 429). Retry briefly with
# exponential backoff, honoring any Retry-After hint. Keep retries short: with
# a provider+model fallback chain it's faster to fail over than to sit through
# a long backoff on a busy endpoint.
_RATE_LIMIT_MAX_RETRIES = 2
_RATE_LIMIT_BASE_DELAY = 2.0  # seconds; doubled each retry
# If a provider asks us to wait longer than this (e.g. a daily-quota cooldown
# of thousands of seconds), don't block — fail over to the next model/provider
# immediately. Waiting out a long cooldown defeats the whole point of the pool.
_MAX_BACKOFF = 20.0  # seconds


@dataclass(frozen=True)
class Provider:
    """One OpenAI-compatible LLM endpoint and its ordered model fallback list."""

    name: str
    base_url: str
    api_key: str
    models: tuple[str, ...]


class AIService:
    """Chat + embeddings over a pool of OpenAI-compatible providers."""

    def __init__(self) -> None:
        self._providers = [
            Provider(
                name=p["name"],
                base_url=p["base_url"],
                api_key=p["api_key"],
                models=tuple(p["models"]),
            )
            for p in settings.llm_providers
        ]
        self._embedding_model = settings.openrouter_embedding_model

    @property
    def enabled(self) -> bool:
        """True when at least one provider has an API key."""
        return any(p.api_key.strip() for p in self._providers)

    @property
    def provider_count(self) -> int:
        return len(self._providers)

    @property
    def model(self) -> str:
        """The primary model (for the /config banner)."""
        for p in self._providers:
            if p.models:
                return p.models[0]
        return ""

    def _headers(self, api_key: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {api_key}",
            "HTTP-Referer": settings.openrouter_app_url,
            "X-Title": settings.openrouter_app_name,
            "Content-Type": "application/json",
        }

    # --- chat completion ---------------------------------------------------

    async def complete(
        self,
        *,
        system: str,
        user: str,
        temperature: float = 0.2,
        max_tokens: int = 1500,
        provider_index: int = 0,
    ) -> str:
        """Run one chat completion and return the assistant text.

        Tries providers starting at ``provider_index`` (round-robin entry for
        bulk work), then the rest as fallback; within each provider it tries
        every configured model. Raises :class:`AIServiceError` only when the
        whole pool is exhausted.
        """
        if not self.enabled:
            raise AIServiceError("No LLM provider API key is configured.")

        order = self._provider_order(provider_index)
        last_error: Exception | None = None
        for provider in order:
            if not provider.api_key.strip():
                continue
            # Rotate this provider's model list by the batch index so different
            # batches start on different models — spreading load across ALL of a
            # provider's models (e.g. all 3 OpenRouter free models) instead of
            # always hammering the first one. Remaining models still serve as
            # fallback within the provider.
            models = _rotate(provider.models, provider_index)
            for model in models:
                try:
                    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                        data = await self._post_chat(
                            client, provider, model, system, user, temperature, max_tokens
                        )
                    return data["choices"][0]["message"]["content"].strip()
                except (AIServiceError, httpx.HTTPError) as exc:
                    last_error = exc
                    logger.warning(
                        "%s/%s failed (%s); trying next.", provider.name, model, exc
                    )
                    continue
                except (KeyError, IndexError) as exc:  # pragma: no cover - defensive
                    last_error = exc
                    logger.warning(
                        "Malformed response from %s/%s; trying next.", provider.name, model
                    )
                    continue

        raise AIServiceError(f"All providers/models failed. Last error: {last_error}")

    def _provider_order(self, start: int) -> list[Provider]:
        """Providers rotated so ``start`` is first, the rest follow as fallback."""
        n = len(self._providers)
        if n == 0:
            return []
        start %= n
        return [self._providers[(start + k) % n] for k in range(n)]

    async def _post_chat(
        self,
        client: httpx.AsyncClient,
        provider: Provider,
        model: str,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
    ) -> dict:
        """POST a chat completion to ``provider`` for ``model``, backing off on 429."""
        payload: dict = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }

        url = f"{provider.base_url}/chat/completions"
        headers = self._headers(provider.api_key)
        response = await client.post(url, headers=headers, json=payload)

        # Rate limited (common on free tiers) — back off and retry.
        attempt = 0
        while response.status_code == 429 and attempt < _RATE_LIMIT_MAX_RETRIES:
            delay = _retry_after_seconds(response) or _RATE_LIMIT_BASE_DELAY * (2**attempt)
            if delay > _MAX_BACKOFF:
                # Long cooldown (e.g. daily quota) — stop retrying this endpoint
                # and let the caller fail over to the next model/provider.
                logger.info(
                    "%s asked for a %.0fs cooldown — failing over instead of waiting.",
                    provider.name, delay,
                )
                break
            logger.info(
                "%s rate limited (429) — retrying in %.0fs (attempt %d/%d).",
                provider.name, delay, attempt + 1, _RATE_LIMIT_MAX_RETRIES,
            )
            await asyncio.sleep(delay)
            response = await client.post(url, headers=headers, json=payload)
            attempt += 1

        if response.status_code == 402:
            affordable = _affordable_tokens(response.text)
            if affordable and affordable < max_tokens:
                logger.info("Low credits — retrying chat with max_tokens=%d.", affordable)
                payload["max_tokens"] = affordable
                response = await client.post(url, headers=headers, json=payload)

        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            logger.error(
                "%s chat error %s: %s",
                provider.name, exc.response.status_code, exc.response.text[:200],
            )
            raise AIServiceError(
                f"AI request failed: {exc.response.status_code}"
            ) from exc

        return response.json()

    # --- embeddings --------------------------------------------------------

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Return embeddings via the primary provider's ``/embeddings`` endpoint.

        Raises :class:`AIServiceError` on failure; the RAG layer falls back to
        a local hashing embedder when this is unavailable.
        """
        if not self.enabled:
            raise AIServiceError("No LLM provider API key is configured.")
        if not texts:
            return []

        provider = next((p for p in self._providers if p.api_key.strip()), None)
        if provider is None:
            raise AIServiceError("No provider with an API key for embeddings.")

        payload = {"model": self._embedding_model, "input": texts}
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                response = await client.post(
                    f"{provider.base_url}/embeddings",
                    headers=self._headers(provider.api_key),
                    json=payload,
                )
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPError as exc:
            logger.warning("Remote embeddings unavailable: %s", exc)
            raise AIServiceError("Embedding request failed.") from exc

        try:
            return [item["embedding"] for item in data["data"]]
        except (KeyError, TypeError) as exc:  # pragma: no cover - defensive
            raise AIServiceError("Malformed embedding response.") from exc


def _rotate(models: tuple[str, ...], k: int) -> tuple[str, ...]:
    """Rotate ``models`` left by ``k`` so batch ``k`` starts on a different one."""
    if not models:
        return models
    k %= len(models)
    return models[k:] + models[:k]


def _retry_after_seconds(response: httpx.Response) -> float | None:
    """Best-effort parse of how long to wait after a 429.

    Honors the ``Retry-After`` header (seconds) and ``X-RateLimit-Reset``
    (epoch ms) when present; returns ``None`` to fall back to exponential
    backoff.
    """
    retry_after = response.headers.get("Retry-After")
    if retry_after:
        try:
            return max(1.0, float(retry_after))
        except ValueError:
            pass
    reset = response.headers.get("X-RateLimit-Reset")
    if reset:
        try:
            import time

            delta = float(reset) / 1000.0 - time.time()
            if 0 < delta < 60:
                return delta
        except ValueError:
            pass
    return None


def _affordable_tokens(error_body: str) -> int | None:
    """Extract the "can only afford N" token hint from a 402 error body."""
    match = re.search(r"can only afford (\d+)", error_body)
    if not match:
        return None
    return max(64, int(match.group(1)) - 16)


# A shared singleton is sufficient — the client is stateless.
ai_service = AIService()
