import socket
import time
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_health_returns_ok_without_database(client: TestClient) -> None:
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ready_returns_503_when_database_unreachable(client: TestClient) -> None:
    response = client.get("/api/v1/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {"database": "error", "storage": "ok"},
    }


@pytest.fixture
def silent_tcp_port() -> Iterator[int]:
    """A port that accepts TCP connections but never speaks, like Docker's port proxy when the
    Postgres container is stopped. A refused connection fails fast; this one hangs."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    try:
        yield server.getsockname()[1]
    finally:
        server.close()


def test_ready_returns_503_promptly_when_database_hangs(silent_tcp_port: int) -> None:
    settings = Settings(
        app_env="test",
        database_url=f"postgresql+psycopg://nobody:nobody@127.0.0.1:{silent_tcp_port}/none",
        database_connect_timeout_seconds=1,
    )
    with TestClient(create_app(settings)) as client:
        started = time.monotonic()
        response = client.get("/api/v1/ready")
        elapsed = time.monotonic() - started

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {"database": "error", "storage": "ok"},
    }
    assert elapsed < 5


@pytest.mark.postgres
def test_ready_returns_200_when_database_reachable(postgres_url: str) -> None:
    settings = Settings(app_env="test", database_url=postgres_url)
    with TestClient(create_app(settings)) as client:
        response = client.get("/api/v1/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "checks": {"database": "ok", "storage": "ok"},
    }


@pytest.mark.postgres
def test_ready_returns_503_when_storage_unavailable(postgres_url: str) -> None:
    settings = Settings(app_env="test", database_url=postgres_url)
    app = create_app(settings)
    app.state.storage = _UnavailableStorage()
    with TestClient(app) as client:
        response = client.get("/api/v1/ready")

    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "ok", "storage": "error"}


class _UnavailableStorage:
    def check(self) -> bool:
        return False


def test_generates_request_id_when_absent(client: TestClient) -> None:
    response = client.get("/api/v1/health")

    uuid.UUID(response.headers["X-Request-ID"])


def test_propagates_safe_client_request_id(client: TestClient) -> None:
    response = client.get("/api/v1/health", headers={"X-Request-ID": "abc-123.def_456"})

    assert response.headers["X-Request-ID"] == "abc-123.def_456"


@pytest.mark.parametrize(
    "unsafe_id",
    ["has space", "x" * 129, "inject\tfield", "../../etc", "<script>"],
)
def test_replaces_unsafe_client_request_id(client: TestClient, unsafe_id: str) -> None:
    response = client.get("/api/v1/health", headers={"X-Request-ID": unsafe_id})

    returned = response.headers["X-Request-ID"]
    assert returned != unsafe_id
    uuid.UUID(returned)


def test_openapi_schema_is_served(client: TestClient) -> None:
    response = client.get("/openapi.json")

    assert response.status_code == 200
    assert "/api/v1/health" in response.json()["paths"]
