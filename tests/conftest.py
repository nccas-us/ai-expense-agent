import os
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url

from app.config import Settings
from app.main import create_app
from app.persistence.db import create_db_engine, database_is_reachable

# Port 1 refuses connections immediately, giving a fast, deterministic "database down" case.
UNREACHABLE_DATABASE_URL = "postgresql+psycopg://nobody:nobody@127.0.0.1:1/none"

# Matches the expense_test database created by docker/postgres/init.sql.
DEFAULT_TEST_DATABASE_URL = "postgresql+psycopg://expense:expense@localhost:55432/expense_test"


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
