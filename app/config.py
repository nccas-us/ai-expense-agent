"""Deployment settings loaded from the environment (and `.env` in development).

Business policy (thresholds, rules, categories) deliberately does not live here;
it belongs in versioned application data. See docs/DESIGN.md §12.
"""

import re
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.security.authentication import DevIdentity

_MIB = 1024 * 1024
_PROVIDER_NAME = re.compile(r"^[a-z][a-z0-9]{1,31}$")
GOOGLE_ISSUER = "https://accounts.google.com"


class OidcProviderSettings(BaseModel):
    """One OpenID Connect identity provider (ADR-020). Google is configured with
    GOOGLE_CLIENT_ID/SECRET; any other provider goes in OIDC_PROVIDERS as JSON."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(min_length=1, max_length=40)
    issuer: str = Field(pattern=r"^https://[^\s]+$")
    client_id: str = Field(min_length=1)
    client_secret: SecretStr
    # Only providers that verify email ownership (Google does) may sign in or activate an
    # invited user by email match; for others the identity must be linked first.
    trust_email: bool = False
    scopes: str = "openid email profile"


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
    # Receipt store (ADR-022): "local" (LocalFileStorage, development and tests) or "s3"
    # (Amazon S3 or an S3-compatible server such as MinIO; production).
    storage_backend: Literal["local", "s3"] = "local"
    # Root for LocalFileStorage. `var/` is gitignored because it holds real receipts.
    storage_local_root: Path = Path("var/storage")
    # S3: credentials come from boto3's default chain (instance role, AWS_* variables), never
    # from here. S3_ENDPOINT_URL only for S3-compatible servers.
    s3_bucket: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
    s3_prefix: str = Field(default="", pattern=r"^([A-Za-z0-9][A-Za-z0-9_.-]*/)*$")
    s3_region: str | None = None
    s3_endpoint_url: str | None = Field(default=None, pattern=r"^https?://[^\s]+$")
    # Sent with every upload, on top of the bucket's default encryption.
    s3_server_side_encryption: Literal["AES256", "aws:kms"] | None = "AES256"
    s3_kms_key_id: str | None = None
    s3_timeout_seconds: float = Field(default=10, gt=0, le=120)

    # Development-only bearer tokens -> identity (ADR-007), as JSON in DEV_AUTH_TOKENS.
    # Tokens are credentials: excluded from repr and model_dump.
    dev_auth_tokens: dict[str, DevIdentity] = Field(default_factory=dict, repr=False, exclude=True)

    # Sign-in (ADR-020). PUBLIC_BASE_URL is the origin users open in the browser (the UI; the
    # API is served under it at /api/v1). It builds OIDC redirect URIs and one-time links, so
    # it must match the host the browser uses exactly (localhost and 127.0.0.1 differ).
    public_base_url: str = Field(default="http://localhost:5173", pattern=r"^https?://[^/\s]+$")
    # Secure cookies work on http://localhost in current browsers; turn off only for clients
    # that refuse them over plain HTTP (tests). Required in production.
    session_cookie_secure: bool = True
    session_max_hours: int = Field(default=12, ge=1, le=24 * 30)
    session_idle_minutes: int = Field(default=120, ge=5, le=24 * 60)
    invite_link_days: int = Field(default=7, ge=1, le=30)
    reset_link_hours: int = Field(default=24, ge=1, le=24 * 7)
    password_sign_in_enabled: bool = True
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    oidc_providers: dict[str, OidcProviderSettings] = Field(default_factory=dict, repr=False)
    oidc_timeout_seconds: float = Field(default=10, gt=0, le=60)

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
    # accepts everything offline and is refused in production; "erpnext" and "quickbooks" post
    # Journal Entries (ADR-017). Read by the API (to queue exports) and the worker (to run them).
    export_adapter: Literal["none", "mock", "erpnext", "quickbooks"] = "mock"
    export_max_attempts: int = Field(default=5, ge=1, le=20)
    export_retry_base_seconds: int = Field(default=60, ge=1, le=3600)
    export_lease_seconds: int = Field(default=300, ge=30, le=86_400)

    # ERPNext (ADR-017). Only the worker reads these. The API user needs permission to read
    # Company and to create and submit Journal Entries.
    erpnext_url: str | None = None
    erpnext_api_key: SecretStr | None = None
    erpnext_api_secret: SecretStr | None = None
    erpnext_company: str | None = None
    # Credited with every claim: a liability account without a party type, such as
    # "Expense Claims Payable - AC". Payable accounts would need an Employee/Supplier party.
    erpnext_credit_account: str | None = None
    erpnext_cost_center: str | None = None
    erpnext_timeout_seconds: float = Field(default=30, gt=0, le=300)

    # QuickBooks Online (ADR-017). Only the worker reads these. The refresh token here seeds
    # the token store; Intuit may rotate it, and the newest one is kept at
    # QBO_TOKEN_STORE_PATH (development; production should use a secret manager).
    qbo_client_id: SecretStr | None = None
    qbo_client_secret: SecretStr | None = None
    qbo_refresh_token: SecretStr | None = None
    qbo_realm_id: str | None = None
    qbo_environment: Literal["sandbox", "production"] = "sandbox"
    # Credited with every claim: an "Other Current Liability" account, e.g. Expense Claims
    # Payable. Accounts Payable would need a vendor on every line.
    qbo_credit_account_id: str | None = None
    qbo_token_store_path: Path = Path("var/qbo/refresh_token")
    qbo_timeout_seconds: float = Field(default=30, gt=0, le=300)

    @field_validator("s3_server_side_encryption", mode="before")
    @classmethod
    def _empty_means_no_encryption_header(cls, value: object) -> object:
        # S3_SERVER_SIDE_ENCRYPTION= (empty) is for S3-compatible servers without SSE support;
        # Amazon S3 still applies the bucket's default encryption.
        return None if value == "" else value

    @field_validator("oidc_providers")
    @classmethod
    def _provider_names(
        cls, providers: dict[str, OidcProviderSettings]
    ) -> dict[str, OidcProviderSettings]:
        for name in providers:
            if not _PROVIDER_NAME.match(name):
                raise ValueError(
                    f"OIDC provider name {name!r} must match {_PROVIDER_NAME.pattern}."
                )
        return providers

    @model_validator(mode="after")
    def _google_is_configured(self) -> Self:
        if bool(self.google_client_id) != bool(self.google_client_secret):
            raise ValueError("GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET go together.")
        if self.google_client_id and "google" in self.oidc_providers:
            raise ValueError("Configure Google with GOOGLE_* or OIDC_PROVIDERS, not both.")
        return self

    def sign_in_providers(self) -> dict[str, OidcProviderSettings]:
        """Every configured OIDC provider, Google included."""
        providers = dict(self.oidc_providers)
        if self.google_client_id and self.google_client_secret:
            providers["google"] = OidcProviderSettings(
                label="Google",
                issuer=GOOGLE_ISSUER,
                client_id=self.google_client_id,
                client_secret=self.google_client_secret,
                trust_email=True,
            )
        return providers

    @model_validator(mode="after")
    def _s3_is_configured(self) -> Self:
        if self.storage_backend == "s3" and not self.s3_bucket:
            raise ValueError("STORAGE_BACKEND=s3 needs S3_BUCKET.")
        if self.s3_kms_key_id and self.s3_server_side_encryption != "aws:kms":
            raise ValueError("S3_KMS_KEY_ID needs S3_SERVER_SIDE_ENCRYPTION=aws:kms.")
        return self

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
    def _erpnext_is_configured(self) -> Self:
        if self.export_adapter != "erpnext":
            return self
        missing = [
            name.upper()
            for name in (
                "erpnext_url",
                "erpnext_api_key",
                "erpnext_api_secret",
                "erpnext_company",
                "erpnext_credit_account",
            )
            if not getattr(self, name)
        ]
        if missing:
            raise ValueError(f"EXPORT_ADAPTER=erpnext needs {', '.join(missing)}.")
        # One attempt makes up to three requests (company, lookup, create).
        if self.export_lease_seconds <= self.erpnext_timeout_seconds * 3:
            raise ValueError("EXPORT_LEASE_SECONDS must exceed 3 x ERPNEXT_TIMEOUT_SECONDS.")
        return self

    @model_validator(mode="after")
    def _quickbooks_is_configured(self) -> Self:
        if self.export_adapter != "quickbooks":
            return self
        missing = [
            name.upper()
            for name in (
                "qbo_client_id",
                "qbo_client_secret",
                "qbo_refresh_token",
                "qbo_realm_id",
                "qbo_credit_account_id",
            )
            if not getattr(self, name)
        ]
        if missing:
            raise ValueError(f"EXPORT_ADAPTER=quickbooks needs {', '.join(missing)}.")
        # One attempt: token refresh, preferences, lookup, create, plus one 401 retry.
        if self.export_lease_seconds <= self.qbo_timeout_seconds * 5:
            raise ValueError("EXPORT_LEASE_SECONDS must exceed 5 x QBO_TIMEOUT_SECONDS.")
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

    @model_validator(mode="after")
    def _secure_sessions_in_production(self) -> Self:
        # Last, so the more specific production checks above report first.
        if self.app_env != "production":
            return self
        if not self.session_cookie_secure:
            raise ValueError("SESSION_COOKIE_SECURE must be true when APP_ENV=production.")
        if not self.public_base_url.startswith("https://"):
            raise ValueError("PUBLIC_BASE_URL must use https when APP_ENV=production.")
        return self
