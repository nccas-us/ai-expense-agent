"""Deployment settings loaded from the environment (and `.env` in development).

Business policy (thresholds, rules, categories) deliberately does not live here;
it belongs in versioned application data. See docs/DESIGN.md §12.
"""

from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.security.authentication import DevIdentity

_MIB = 1024 * 1024


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # Required with no default so a misconfigured deployment fails at startup instead of
    # silently connecting to a developer database. SecretStr keeps the password out of reprs.
    database_url: SecretStr
    # Bounds how long a connection attempt may block (readiness probes, requests). Without it a
    # half-open endpoint, such as a proxy whose backend is down, hangs callers indefinitely.
    database_connect_timeout_seconds: int = Field(default=5, ge=1, le=60)

    max_upload_bytes: int = Field(default=10 * _MIB, ge=1, le=50 * _MIB)
    # Root for LocalFileStorage. `var/` is gitignored because it holds real receipts.
    storage_local_root: Path = Path("var/storage")

    # Development-only bearer tokens -> identity (ADR-007), as JSON in DEV_AUTH_TOKENS.
    # Tokens are credentials: excluded from repr and model_dump.
    dev_auth_tokens: dict[str, DevIdentity] = Field(default_factory=dict, repr=False, exclude=True)

    # Receipt extraction (ADR-009, ADR-011). "mock" returns a fixed synthetic extraction for
    # offline development and is refused in production. "ollama" runs a local model (no API
    # cost; receipts stay on the machine). Only the worker reads provider settings.
    ai_provider: Literal["mock", "anthropic", "ollama"] = "mock"
    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = "claude-haiku-5-5"
    anthropic_max_tokens: int = Field(default=4096, ge=256, le=32_000)
    anthropic_timeout_seconds: float = Field(default=120, gt=0, le=600)
    # SDK-level retries within one attempt, for brief blips. Job-level retries are separate.
    anthropic_max_retries: int = Field(default=2, ge=0, le=5)

    ollama_base_url: str = "http://localhost:11434"
    # Evaluated 2026-10-12 (TESTING_EVALUATION §3): far below Claude; a free fallback only.
    # llama3.2-vision:11b does not load on Ollama 0.40.3 (ADR-011).
    ollama_model: str = "qwen2.5vl:7b"
    ollama_max_tokens: int = Field(default=2048, ge=256, le=32_000)
    # Local inference is slower than the API, and the first call also loads the model into
    # memory. No client-side retries: a failed call is retried by the job runner.
    ollama_timeout_seconds: float = Field(default=300, gt=0, le=3600)

    # Extraction worker (ADR-010).
    extraction_max_attempts: int = Field(default=3, ge=1, le=10)
    extraction_retry_base_seconds: int = Field(default=30, ge=1, le=3600)
    # A RUNNING job whose lease is older than this is presumed abandoned and reclaimed.
    extraction_lease_seconds: int = Field(default=600, ge=30, le=86_400)
    worker_poll_interval_seconds: float = Field(default=2.0, gt=0, le=60)

    # Accounting/ERP export (ADR-016). "none" leaves approved claims at APPROVED; "mock"
    # accepts everything offline and is refused in production. Read by the API (to queue
    # exports) and the worker (to run them).
    export_adapter: Literal["none", "mock"] = "mock"
    export_max_attempts: int = Field(default=5, ge=1, le=20)
    export_retry_base_seconds: int = Field(default=60, ge=1, le=3600)
    export_lease_seconds: int = Field(default=300, ge=30, le=86_400)

    @model_validator(mode="after")
    def _forbid_dev_auth_in_production(self) -> Self:
        if self.app_env == "production" and self.dev_auth_tokens:
            raise ValueError("DEV_AUTH_TOKENS must not be set when APP_ENV=production.")
        return self

    @model_validator(mode="after")
    def _forbid_mock_ai_in_production(self) -> Self:
        if self.app_env == "production" and self.ai_provider == "mock":
            raise ValueError("AI_PROVIDER=mock must not be used when APP_ENV=production.")
        return self

    @model_validator(mode="after")
    def _forbid_mock_export_in_production(self) -> Self:
        if self.app_env == "production" and self.export_adapter == "mock":
            raise ValueError("EXPORT_ADAPTER=mock must not be used when APP_ENV=production.")
        return self

    @model_validator(mode="after")
    def _lease_outlives_provider_call(self) -> Self:
        # Otherwise a slow but healthy call could be reclaimed and run twice concurrently.
        if self.ai_provider == "ollama":
            worst_case_call = self.ollama_timeout_seconds
            limit = "OLLAMA_TIMEOUT_SECONDS"
        else:
            worst_case_call = self.anthropic_timeout_seconds * (self.anthropic_max_retries + 1)
            limit = "ANTHROPIC_TIMEOUT_SECONDS x (ANTHROPIC_MAX_RETRIES + 1)"
        if self.extraction_lease_seconds <= worst_case_call:
            raise ValueError(f"EXTRACTION_LEASE_SECONDS must exceed {limit}.")
        return self
