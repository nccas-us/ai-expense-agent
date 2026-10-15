import pytest
from pydantic import ValidationError

from app.config import Settings

DB_URL = "postgresql+psycopg://user:s3cret-pw@localhost:55432/expense"


def test_database_url_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValidationError, match="database_url"):
        Settings(_env_file=None)


def test_reads_values_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DB_URL)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    monkeypatch.setenv("AI_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-test-model")
    monkeypatch.setenv("EXPORT_ADAPTER", "none")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://expenses.example.com")

    settings = Settings(_env_file=None)

    assert settings.database_url.get_secret_value() == DB_URL
    assert settings.app_env == "production"
    assert settings.log_level == "WARNING"
    assert settings.ai_provider == "anthropic"
    assert settings.anthropic_model == "claude-test-model"
    assert settings.export_adapter == "none"


def test_database_password_not_exposed_in_repr() -> None:
    settings = Settings(_env_file=None, database_url=DB_URL)
    assert "s3cret-pw" not in repr(settings)
    assert "s3cret-pw" not in str(settings.model_dump())


def test_rejects_unknown_app_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DB_URL)
    monkeypatch.setenv("APP_ENV", "staging-ish")
    with pytest.raises(ValidationError, match="app_env"):
        Settings(_env_file=None)


@pytest.mark.parametrize("timeout", ["0", "61"])
def test_rejects_out_of_range_connect_timeout(
    monkeypatch: pytest.MonkeyPatch, timeout: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", DB_URL)
    monkeypatch.setenv("DATABASE_CONNECT_TIMEOUT_SECONDS", timeout)
    with pytest.raises(ValidationError, match="database_connect_timeout_seconds"):
        Settings(_env_file=None)


def test_ai_provider_defaults_to_offline_mock() -> None:
    assert Settings(_env_file=None, database_url=DB_URL).ai_provider == "mock"


def test_refuses_mock_ai_provider_in_production() -> None:
    with pytest.raises(ValidationError, match="AI_PROVIDER=mock"):
        Settings(_env_file=None, database_url=DB_URL, app_env="production", ai_provider="mock")


def test_export_defaults_to_offline_mock() -> None:
    assert Settings(_env_file=None, database_url=DB_URL).export_adapter == "mock"


def test_refuses_mock_export_in_production() -> None:
    with pytest.raises(ValidationError, match="EXPORT_ADAPTER=mock"):
        Settings(
            _env_file=None,
            database_url=DB_URL,
            app_env="production",
            ai_provider="anthropic",
            export_adapter="mock",
        )


def test_anthropic_api_key_not_exposed_in_repr() -> None:
    settings = Settings(
        _env_file=None, database_url=DB_URL, ai_provider="anthropic", anthropic_api_key="sk-secret"
    )
    assert "sk-secret" not in repr(settings)
    assert "sk-secret" not in str(settings.model_dump())


def test_lease_must_outlive_worst_case_provider_call() -> None:
    # 100 s timeout x (2 retries + 1) = 300 s; a 300 s lease could expire mid-call.
    with pytest.raises(ValidationError, match="EXTRACTION_LEASE_SECONDS"):
        Settings(
            _env_file=None,
            database_url=DB_URL,
            anthropic_timeout_seconds=100,
            anthropic_max_retries=2,
            extraction_lease_seconds=300,
        )
    Settings(
        _env_file=None,
        database_url=DB_URL,
        anthropic_timeout_seconds=100,
        anthropic_max_retries=2,
        extraction_lease_seconds=301,
    )


def test_storage_defaults_to_local_files() -> None:
    assert Settings(_env_file=None, database_url=DB_URL).storage_backend == "local"


def test_s3_storage_needs_a_bucket() -> None:
    with pytest.raises(ValidationError, match="S3_BUCKET"):
        Settings(_env_file=None, database_url=DB_URL, storage_backend="s3")


def test_kms_key_needs_kms_encryption() -> None:
    with pytest.raises(ValidationError, match="S3_KMS_KEY_ID"):
        Settings(
            _env_file=None,
            database_url=DB_URL,
            storage_backend="s3",
            s3_bucket="receipts-prod",
            s3_kms_key_id="alias/receipts",
        )


@pytest.mark.parametrize("field", [{"s3_bucket": "Bad_Bucket"}, {"s3_prefix": "/receipts"}])
def test_rejects_malformed_s3_names(field: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url=DB_URL, **field)  # type: ignore[arg-type]


def test_empty_server_side_encryption_sends_no_header() -> None:
    settings = Settings(_env_file=None, database_url=DB_URL, s3_server_side_encryption="")
    assert settings.s3_server_side_encryption is None
