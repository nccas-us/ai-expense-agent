import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.engine import make_url

from app.config import Settings
from app.main import create_app
from app.persistence.db import create_db_engine, database_is_reachable
from app.security.authentication import DevIdentity
from app.security.principal import Principal, Role

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Port 1 refuses connections immediately, giving a fast, deterministic "database down" case.
UNREACHABLE_DATABASE_URL = "postgresql+psycopg://nobody:nobody@127.0.0.1:1/none"

# Matches the expense_test database created by docker/postgres/init.sql.
DEFAULT_TEST_DATABASE_URL = "postgresql+psycopg://expense:expense@localhost:55432/expense_test"

ORG_A = uuid.UUID("0a000000-0000-4000-8000-000000000000")
ORG_B = uuid.UUID("0b000000-0000-4000-8000-000000000000")


@dataclass(frozen=True)
class TestIdentity:
    __test__ = False  # not a pytest test class

    token: str
    identity: DevIdentity

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    @property
    def principal(self) -> Principal:
        return Principal(
            user_id=self.identity.user_id,
            organization_id=self.identity.organization_id,
            roles=self.identity.roles,
        )


def _identity(name: str, org: uuid.UUID, *roles: Role) -> TestIdentity:
    return TestIdentity(
        token=f"test-token-{name}",
        identity=DevIdentity(user_id=uuid.uuid4(), organization_id=org, roles=frozenset(roles)),
    )


EMPLOYEE_A = _identity("employee-a", ORG_A, Role.EMPLOYEE)
EMPLOYEE_A2 = _identity("employee-a2", ORG_A, Role.EMPLOYEE)
FINANCE_A = _identity("finance-a", ORG_A, Role.EMPLOYEE, Role.FINANCE)
AUDITOR_A = _identity("auditor-a", ORG_A, Role.AUDITOR)
APPROVER_ONLY_A = _identity("approver-a", ORG_A, Role.APPROVER)
APPROVER_A2 = _identity("approver-a2", ORG_A, Role.APPROVER)
# Holds both approval roles: exercises "one person can't fill two steps".
APPROVER_FINANCE_A = _identity("approver-finance-a", ORG_A, Role.APPROVER, Role.FINANCE)
ADMIN_A = _identity("admin-a", ORG_A, Role.ADMIN)
ADMIN_B = _identity("admin-b", ORG_B, Role.ADMIN)
EMPLOYEE_B = _identity("employee-b", ORG_B, Role.EMPLOYEE)
FINANCE_B = _identity("finance-b", ORG_B, Role.EMPLOYEE, Role.FINANCE)

ALL_IDENTITIES = (
    EMPLOYEE_A,
    EMPLOYEE_A2,
    FINANCE_A,
    AUDITOR_A,
    APPROVER_ONLY_A,
    APPROVER_A2,
    APPROVER_FINANCE_A,
    ADMIN_A,
    EMPLOYEE_B,
    FINANCE_B,
    ADMIN_B,
)
DEV_AUTH_TOKENS = {i.token: i.identity for i in ALL_IDENTITIES}


def alembic_config(database_url: str) -> Config:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.attributes["database_url"] = database_url
    return config


@pytest.fixture
def settings() -> Settings:
    return Settings(app_env="test", database_url=UNREACHABLE_DATABASE_URL)


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.fixture(scope="session")
def postgres_url() -> str:
    """URL of a disposable test database. Deliberately ignores DATABASE_URL: tests run
    destructive migrations (downgrade to base), so they must never touch a dev/prod database."""
    url = os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_DATABASE_URL)
    database = make_url(url).database or ""
    if not database.endswith("_test"):
        pytest.fail(f"Refusing to run against database {database!r}: name must end with '_test'.")

    engine = create_db_engine(url)
    try:
        reachable = database_is_reachable(engine)
    finally:
        engine.dispose()

    if not reachable:
        message = "PostgreSQL test database unreachable (start it with `docker compose up -d`)."
        if os.environ.get("REQUIRE_POSTGRES") == "1":
            pytest.fail(message)
        pytest.skip(message)
    return url


@pytest.fixture(scope="session")
def migrated_postgres_url(postgres_url: str) -> str:
    command.upgrade(alembic_config(postgres_url), "head")
    return postgres_url


# Every application table; TRUNCATE takes them together, so FK order doesn't matter.
_TABLES = (
    "user_sessions",
    "oidc_login_requests",
    "auth_links",
    "user_identities",
    "password_credentials",
    "users",
    "organizations",
    "export_jobs",
    "expense_claim_items",
    "notification_outbox",
    "approval_actions",
    "approval_requests",
    "expense_claims",
    "approver_assignments",
    "duplicate_findings",
    "policy_rule_results",
    "expense_assessments",
    "policy_rules",
    "policy_sets",
    "category_recommendations",
    "expense_draft_revisions",
    "expense_drafts",
    "merchant_category_mappings",
    "expense_categories",
    "receipt_extractions",
    "receipts",
    "processing_jobs",
    "audit_events",
)


@pytest.fixture
def db_engine(migrated_postgres_url: str) -> Iterator[Engine]:
    """Engine on a migrated test database whose tables are emptied before each test."""
    engine = create_db_engine(migrated_postgres_url)
    with engine.begin() as connection:
        # TRUNCATE bypasses the append-only row triggers; acceptable for test isolation.
        connection.execute(text(f"TRUNCATE {', '.join(_TABLES)}"))
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def storage_root(tmp_path: Path) -> Path:
    return tmp_path / "storage"


@pytest.fixture
def api_settings(migrated_postgres_url: str, storage_root: Path) -> Settings:
    return Settings(
        app_env="test",
        database_url=migrated_postgres_url,
        storage_local_root=storage_root,
        max_upload_bytes=64 * 1024,
        dev_auth_tokens=DEV_AUTH_TOKENS,
        # Export tests opt in with their own settings (tests/integration/test_claim_exports.py).
        export_adapter="none",
    )


@pytest.fixture
def api_client(api_settings: Settings, db_engine: Engine) -> Iterator[TestClient]:
    with TestClient(create_app(api_settings)) as test_client:
        yield test_client
