"""Application configuration.

Settings are loaded from environment variables (and an optional ``.env`` file)
using ``pydantic-settings``. Importing :data:`settings` anywhere in the app
gives a single, validated, strongly-typed configuration object.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Project root = the `backend/` directory (two levels up from this file).
BACKEND_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Strongly-typed application settings.

    Every field maps to an environment variable of the same (upper-cased) name.
    Defaults are chosen so the project runs locally with zero configuration,
    except for ``OPENROUTER_API_KEY`` which is required for AI features.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- AI / OpenRouter ---
    openrouter_api_key: str = Field(default="", alias="OPENROUTER_API_KEY")
    openrouter_model: str = Field(
        default="anthropic/claude-sonnet-4-6", alias="OPENROUTER_MODEL"
    )
    # Optional comma-separated fallback models. OpenRouter automatically routes
    # to the next one if the primary is unavailable/rate-limited — useful with
    # free models, which are frequently busy (HTTP 429).
    openrouter_fallback_models: str = Field(
        default="", alias="OPENROUTER_FALLBACK_MODELS"
    )
    openrouter_embedding_model: str = Field(
        default="openai/text-embedding-3-small", alias="OPENROUTER_EMBEDDING_MODEL"
    )
    # Embeddings power RAG retrieval. They default to the deterministic local
    # embedder because (a) it is free and reliable, and (b) a fixed-dimension
    # vector store cannot mix embedders of different dimensions. Chat *answers*
    # always use the OpenRouter LLM regardless of this setting. Opt in to remote
    # embeddings only if your provider/model reliably supports the /embeddings
    # endpoint.
    use_openrouter_embeddings: bool = Field(
        default=False, alias="USE_OPENROUTER_EMBEDDINGS"
    )
    openrouter_base_url: str = Field(
        default="https://openrouter.ai/api/v1", alias="OPENROUTER_BASE_URL"
    )
    openrouter_app_url: str = Field(
        default="http://localhost:3000", alias="OPENROUTER_APP_URL"
    )
    openrouter_app_name: str = Field(
        default="AI Documentation Engine", alias="OPENROUTER_APP_NAME"
    )

    # --- Database ---
    database_url: str = Field(
        default="sqlite:///./docengine.db", alias="DATABASE_URL"
    )

    # --- GitHub webhook ---
    # Shared secret used to verify the HMAC signature GitHub sends with each
    # push event. Leave empty to disable the webhook endpoint (it then returns
    # 503 so changes can't be triggered without a configured secret).
    github_webhook_secret: str = Field(default="", alias="GITHUB_WEBHOOK_SECRET")

    # --- Background polling ---
    # When enabled, a background task periodically checks each ready repository's
    # remote HEAD and, when it has advanced, pulls the new commits and re-runs
    # change detection automatically — no webhook or manual click required.
    polling_enabled: bool = Field(default=True, alias="POLLING_ENABLED")
    polling_interval_seconds: int = Field(
        default=120, alias="POLLING_INTERVAL_SECONDS"
    )

    # --- Provider pool ---
    # Optional JSON array of LLM providers, distributed across during bulk doc
    # generation so each provider's rate-limit bucket only sees a fraction of
    # the load. Each entry: {"name", "base_url", "api_key", "models": [...]}.
    # When empty, a single provider is derived from the OPENROUTER_* settings.
    llm_pool: str = Field(default="", alias="LLM_POOL")

    # --- Doc generation ---
    # Maximum number of entity documentation LLM calls to run concurrently.
    # Higher values cut total generation time at the cost of more parallel load
    # on the provider (and your rate limit). 1 restores fully-serial behavior.
    doc_generation_concurrency: int = Field(
        default=6, alias="DOC_GENERATION_CONCURRENCY"
    )
    # Number of entities documented per LLM call. Batching several entities into
    # one request slashes the number of calls (and the token burst) — the main
    # lever against free-tier rate limits. 1 disables batching.
    doc_generation_batch_size: int = Field(
        default=5, alias="DOC_GENERATION_BATCH_SIZE"
    )

    # --- CORS ---
    cors_origins: str = Field(default="http://localhost:3000", alias="CORS_ORIGINS")

    # --- Storage directories ---
    repositories_dir: str = Field(default="../repositories", alias="REPOSITORIES_DIR")
    docs_storage_dir: str = Field(default="../docs_storage", alias="DOCS_STORAGE_DIR")
    vector_storage_dir: str = Field(
        default="../vector_storage", alias="VECTOR_STORAGE_DIR"
    )

    # --- Derived helpers ---------------------------------------------------

    @property
    def cors_origin_list(self) -> list[str]:
        """CORS origins as a clean list."""
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def openrouter_model_list(self) -> list[str]:
        """Primary model followed by any configured fallback models."""
        models = [self.openrouter_model.strip()]
        models += [
            m.strip()
            for m in self.openrouter_fallback_models.split(",")
            if m.strip()
        ]
        # De-duplicate while preserving order.
        seen: set[str] = set()
        return [m for m in models if m and not (m in seen or seen.add(m))]

    @property
    def repositories_path(self) -> Path:
        return self._resolve(self.repositories_dir)

    @property
    def docs_storage_path(self) -> Path:
        return self._resolve(self.docs_storage_dir)

    @property
    def vector_storage_path(self) -> Path:
        return self._resolve(self.vector_storage_dir)

    @property
    def llm_providers(self) -> list[dict]:
        """The ordered LLM provider pool.

        Parses :attr:`llm_pool` (JSON) when set; otherwise derives a single
        provider from the legacy ``OPENROUTER_*`` settings so existing configs
        keep working unchanged.
        """
        raw = self.llm_pool.strip()
        if raw:
            try:
                parsed = json.loads(raw)
                providers: list[dict] = []
                for entry in parsed:
                    models = entry.get("models") or (
                        [entry["model"]] if entry.get("model") else []
                    )
                    base_url = str(entry.get("base_url", "")).rstrip("/")
                    if not base_url:
                        continue
                    providers.append(
                        {
                            "name": entry.get("name") or base_url,
                            "base_url": base_url,
                            "api_key": str(entry.get("api_key", "")),
                            "models": [str(m).strip() for m in models if str(m).strip()],
                        }
                    )
                if providers:
                    return providers
            except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
                # Malformed pool — fall back to the single-provider config below.
                pass

        return [
            {
                "name": "primary",
                "base_url": self.openrouter_base_url.rstrip("/"),
                "api_key": self.openrouter_api_key,
                "models": self.openrouter_model_list,
            }
        ]

    @property
    def ai_enabled(self) -> bool:
        """True when at least one pool provider has an API key configured."""
        return any(p["api_key"].strip() for p in self.llm_providers)

    def _resolve(self, value: str) -> Path:
        """Resolve a (possibly relative) storage path against the backend root."""
        path = Path(value)
        if not path.is_absolute():
            path = (BACKEND_ROOT / path).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path


@lru_cache
def get_settings() -> Settings:
    """Return a cached settings instance (singleton)."""
    return Settings()


settings = get_settings()
