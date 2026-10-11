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

    @model_validator(mode="after")
    def _forbid_dev_auth_in_production(self) -> Self:
        if self.app_env == "production" and self.dev_auth_tokens:
            raise ValueError("DEV_AUTH_TOKENS must not be set when APP_ENV=production.")
        return self
