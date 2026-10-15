"""Failure paths of ReceiptIntakeService against a real database: storage outages, transaction
failures after the artifact is stored, and the concurrent idempotency-key race."""

import io
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.domain.errors import StorageUnavailable
from app.integrations.storage.base import ObjectStorageError
from app.integrations.storage.local import LocalFileStorage
from app.persistence.models import AuditEvent, ProcessingJob, Receipt
from app.persistence.repositories.audit_events import AuditEventRepository
from app.persistence.repositories.receipts import ReceiptRepository
from app.services.receipts import ReceiptIntakeService
from tests.conftest import EMPLOYEE_A
from tests.fixtures import receipt_files

pytestmark = pytest.mark.postgres


class _UnavailableStorage:
    def put(self, key: str, data: bytes, content_type: str) -> None:
        raise ObjectStorageError("bucket unreachable")

    def get(self, key: str) -> bytes:
        raise ObjectStorageError("bucket unreachable")

    def delete(self, key: str) -> None:
        raise ObjectStorageError("bucket unreachable")

    def check(self) -> bool:
        return False


def _count(engine: Engine, model: type[Any]) -> int:
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(model)) or 0


def _upload(service: ReceiptIntakeService, data: bytes, key: str | None = None) -> Any:
    return service.upload(
        EMPLOYEE_A.principal,
        io.BytesIO(data),
        declared_content_type="application/pdf",
        filename="r.pdf",
        idempotency_key=key,
        request_id="req-test",
    )


def test_storage_outage_returns_503_and_writes_nothing(
    api_client: TestClient, db_engine: Engine
) -> None:
    api_client.app.state.storage = _UnavailableStorage()  # type: ignore[attr-defined]

    response = api_client.post(
        "/api/v1/receipts",
        files={"file": ("r.pdf", receipt_files.pdf(), "application/pdf")},
        headers=EMPLOYEE_A.headers,
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "STORAGE_UNAVAILABLE"
    assert "bucket unreachable" not in response.text  # adapter internals not leaked
    assert _count(db_engine, Receipt) == 0


def test_transaction_failure_removes_stored_artifact(
    db_engine: Engine, storage_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_append(self: AuditEventRepository, event: AuditEvent) -> None:
        raise RuntimeError("simulated audit write failure")

    monkeypatch.setattr(AuditEventRepository, "append", fail_append)

    with Session(db_engine) as session:
        service = ReceiptIntakeService(session, LocalFileStorage(storage_root), 64 * 1024)
        with pytest.raises(RuntimeError, match="simulated"):
            _upload(service, receipt_files.pdf("tx-fail"))

    # All-or-nothing: no receipt without its audit event, and no orphaned artifact.
    assert _count(db_engine, Receipt) == 0
    assert _count(db_engine, ProcessingJob) == 0
    assert [p for p in storage_root.rglob("*") if p.is_file()] == []


def test_lost_idempotency_race_returns_winner_and_cleans_up(
    db_engine: Engine, storage_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulates two concurrent requests with the same key: the loser's pre-check sees no
    receipt (the winner hasn't committed yet), so it reaches the INSERT and hits the unique
    constraint. It must return the winner's result, not a 500 or a second receipt."""
    data = receipt_files.pdf("race")
    storage = LocalFileStorage(storage_root)

    with Session(db_engine) as winner_session:
        winner = _upload(ReceiptIntakeService(winner_session, storage, 64 * 1024), data, "race-key")

    real_lookup = ReceiptRepository.get_by_idempotency_key
    calls = {"n": 0}

    def stale_first_lookup(self: ReceiptRepository, *args: Any) -> Receipt | None:
        calls["n"] += 1
        return None if calls["n"] == 1 else real_lookup(self, *args)

    monkeypatch.setattr(ReceiptRepository, "get_by_idempotency_key", stale_first_lookup)

    with Session(db_engine) as loser_session:
        loser = _upload(ReceiptIntakeService(loser_session, storage, 64 * 1024), data, "race-key")

    assert calls["n"] == 2  # pre-check, then post-conflict lookup
    assert loser.receipt_id == winner.receipt_id
    assert loser.processing_job_id == winner.processing_job_id
    assert loser.replayed is True
    assert _count(db_engine, Receipt) == 1
    assert _count(db_engine, AuditEvent) == 1
    assert len([p for p in storage_root.rglob("*") if p.is_file()]) == 1


def test_storage_error_maps_to_domain_error(db_engine: Engine) -> None:
    with Session(db_engine) as session:
        service = ReceiptIntakeService(session, _UnavailableStorage(), 64 * 1024)
        with pytest.raises(StorageUnavailable):
            _upload(service, receipt_files.pdf(str(uuid.uuid4())))
