"""Deployment settings loaded from the environment (and `.env` in development).

Business policy (thresholds, rules, categories) deliberately does not live here;
it belongs in versioned application data. See docs/DESIGN.md §12.
"""

from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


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
