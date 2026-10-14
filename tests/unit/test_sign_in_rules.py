"""Password rules, token helpers and sign-in settings (ADR-020)."""

import base64
import hashlib
from typing import Any

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.domain.errors import InvalidInput
from app.security.passwords import (
    check_password_policy,
    hash_password,
    needs_rehash,
    normalize_email,
    verify_password,
)
from app.security.tokens import new_token, pkce_challenge, token_digest

DB = "postgresql+psycopg://u:p@localhost/x"
GOOD = "four random words here"


class TestPasswords:
    def test_hash_is_argon2id_and_verifies(self) -> None:
        hashed = hash_password(GOOD)
        assert hashed.startswith("$argon2id$")
        assert GOOD not in hashed
        assert verify_password(hashed, GOOD)
        assert not verify_password(hashed, GOOD + "!")
        assert not needs_rehash(hashed)

    def test_missing_or_corrupt_hash_never_verifies(self) -> None:
        assert not verify_password(None, GOOD)
        assert not verify_password("not-a-hash", GOOD)

    @pytest.mark.parametrize(
        "password", ["short", "x" * 129, "abababababababab", "Pat@Example.com"]
    )
    def test_policy_refusals(self, password: str) -> None:
        with pytest.raises(InvalidInput) as raised:
            check_password_policy(password, email="pat@example.com")
        assert raised.value.details == {"field": "password"}
        assert password not in raised.value.message

    def test_policy_accepts_passphrases(self) -> None:
        check_password_policy(GOOD, email="pat@example.com")
        check_password_policy("Ünïcödé pässwörd ✓", email=None)


class TestEmails:
    def test_normalized(self) -> None:
        assert normalize_email("  Pat.Person@Example.COM ") == "pat.person@example.com"

    @pytest.mark.parametrize("email", ["", "pat", "pat@", "@example.com", "a b@example.com"])
    def test_malformed(self, email: str) -> None:
        with pytest.raises(InvalidInput):
            normalize_email(email)


def test_tokens_are_random_and_stored_as_digests() -> None:
    first, second = new_token(), new_token()
    assert first != second and len(first) >= 43
    assert token_digest(first) == hashlib.sha256(first.encode()).digest()


def test_pkce_s256_matches_rfc_7636_example() -> None:
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert pkce_challenge(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    assert (
        pkce_challenge(verifier)
        == base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )


class TestSettings:
    def _settings(self, **values: Any) -> Settings:
        return Settings(database_url=DB, _env_file=None, **values)

    def test_google_becomes_a_trusted_provider(self) -> None:
        settings = self._settings(
            google_client_id="id",
            google_client_secret="xyz-private-value",  # noqa: S106 (test value)
        )
        google = settings.sign_in_providers()["google"]
        assert (google.issuer, google.trust_email, google.label) == (
            "https://accounts.google.com",
            True,
            "Google",
        )
        assert "xyz-private-value" not in repr(settings)

    def test_google_needs_both_values(self) -> None:
        with pytest.raises(ValidationError, match="go together"):
            self._settings(google_client_id="id")

    def test_other_providers_are_configuration(self) -> None:
        settings = self._settings(
            oidc_providers={
                "okta": {
                    "label": "Okta",
                    "issuer": "https://acme.okta.com",
                    "client_id": "c",
                    "client_secret": "s",
                }
            }
        )
        assert settings.sign_in_providers()["okta"].trust_email is False
        with pytest.raises(ValidationError):
            self._settings(
                oidc_providers={
                    "okta": {
                        "label": "O",
                        "issuer": "http://plain",
                        "client_id": "c",
                        "client_secret": "s",
                    }
                }
            )
        with pytest.raises(ValidationError, match="must match"):
            self._settings(
                oidc_providers={
                    "Bad Name": {
                        "label": "O",
                        "issuer": "https://x",
                        "client_id": "c",
                        "client_secret": "s",
                    }
                }
            )

    def test_production_requires_secure_sessions(self) -> None:
        production = {"app_env": "production", "ai_provider": "anthropic", "export_adapter": "none"}
        with pytest.raises(ValidationError, match="SESSION_COOKIE_SECURE"):
            self._settings(**production, session_cookie_secure=False)
        with pytest.raises(ValidationError, match="https"):
            self._settings(**production, public_base_url="http://expenses.example.com")
        self._settings(**production, public_base_url="https://expenses.example.com")
