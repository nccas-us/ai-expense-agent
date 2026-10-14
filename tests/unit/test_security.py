import json
import uuid

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.security.authentication import DevIdentity, DevTokenAuthenticator
from app.security.authorization import can_upload_receipt, can_view_receipt
from app.security.principal import Principal, Role

DB_URL = "postgresql+psycopg://user:pw@localhost:55432/expense"
ORG = uuid.uuid4()
OWNER = uuid.uuid4()


def _principal(*roles: Role, user_id: uuid.UUID | None = None) -> Principal:
    return Principal(user_id=user_id or uuid.uuid4(), organization_id=ORG, roles=frozenset(roles))


def _identity(*roles: Role) -> DevIdentity:
    return DevIdentity(user_id=uuid.uuid4(), organization_id=ORG, roles=frozenset(roles))


class TestDevTokenAuthenticator:
    def test_known_token_yields_principal(self) -> None:
        identity = _identity(Role.EMPLOYEE)
        principal = DevTokenAuthenticator({"tok-1": identity}).authenticate("tok-1")
        assert principal == Principal(identity.user_id, identity.organization_id, identity.roles)

    @pytest.mark.parametrize("token", ["", "tok", "tok-1 ", "TOK-1", "tok-10"])
    def test_unknown_token_yields_none(self, token: str) -> None:
        assert (
            DevTokenAuthenticator({"tok-1": _identity(Role.EMPLOYEE)}).authenticate(token) is None
        )

    def test_identity_requires_at_least_one_role(self) -> None:
        with pytest.raises(ValidationError):
            DevIdentity(user_id=uuid.uuid4(), organization_id=ORG, roles=frozenset())


class TestDevAuthSettings:
    def test_parses_tokens_from_json_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        user_id = uuid.uuid4()
        monkeypatch.setenv("DATABASE_URL", DB_URL)
        monkeypatch.setenv(
            "DEV_AUTH_TOKENS",
            json.dumps(
                {
                    "dev-tok": {
                        "user_id": str(user_id),
                        "organization_id": str(ORG),
                        "roles": ["EMPLOYEE"],
                    }
                }
            ),
        )
        settings = Settings(_env_file=None)
        assert settings.dev_auth_tokens["dev-tok"].user_id == user_id

    def test_refuses_dev_tokens_in_production(self) -> None:
        with pytest.raises(ValidationError, match="DEV_AUTH_TOKENS"):
            Settings(
                _env_file=None,
                app_env="production",
                database_url=DB_URL,
                ai_provider="anthropic",
                dev_auth_tokens={"tok": _identity(Role.EMPLOYEE)},
            )

    def test_production_without_dev_tokens_is_allowed(self) -> None:
        settings = Settings(
            _env_file=None,
            app_env="production",
            database_url=DB_URL,
            ai_provider="anthropic",
            export_adapter="none",
            public_base_url="https://expenses.example.com",
        )
        assert settings.dev_auth_tokens == {}

    def test_tokens_hidden_from_repr_and_dump(self) -> None:
        settings = Settings(
            _env_file=None,
            database_url=DB_URL,
            dev_auth_tokens={"super-secret-token": _identity(Role.EMPLOYEE)},
        )
        assert "super-secret-token" not in repr(settings)
        assert "super-secret-token" not in str(settings.model_dump())


class TestReceiptAuthorization:
    @pytest.mark.parametrize(
        ("roles", "allowed"),
        [
            ((Role.EMPLOYEE,), True),
            ((Role.EMPLOYEE, Role.FINANCE), True),
            ((Role.APPROVER,), False),
            ((Role.AUDITOR,), False),
            ((Role.ADMIN,), False),
        ],
    )
    def test_only_employees_upload(self, roles: tuple[Role, ...], allowed: bool) -> None:
        assert can_upload_receipt(_principal(*roles)) is allowed

    def test_owner_can_view_own_receipt(self) -> None:
        assert can_view_receipt(_principal(Role.EMPLOYEE, user_id=OWNER), OWNER)

    @pytest.mark.parametrize(
        ("roles", "allowed"),
        [
            ((Role.EMPLOYEE,), False),
            ((Role.APPROVER,), False),
            ((Role.FINANCE,), True),
            ((Role.ADMIN,), True),
            ((Role.AUDITOR,), True),
        ],
    )
    def test_non_owner_access_by_role(self, roles: tuple[Role, ...], allowed: bool) -> None:
        assert can_view_receipt(_principal(*roles), OWNER) is allowed
