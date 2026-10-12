import hashlib
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.persistence.models import AuditEvent, ProcessingJob, Receipt
from tests.conftest import (
    APPROVER_ONLY_A,
    AUDITOR_A,
    EMPLOYEE_A,
    EMPLOYEE_A2,
    EMPLOYEE_B,
    FINANCE_A,
    FINANCE_B,
    TestIdentity,
)
from tests.fixtures import receipt_files

pytestmark = pytest.mark.postgres

UPLOAD_URL = "/api/v1/receipts"


def upload(
    client: TestClient,
    who: TestIdentity,
    data: bytes,
    *,
    filename: str = "receipt.pdf",
    content_type: str = "application/pdf",
    idempotency_key: str | None = None,
) -> Response:
    headers = dict(who.headers)
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    response: Response = client.post(
        UPLOAD_URL, files={"file": (filename, data, content_type)}, headers=headers
    )
    return response


def count(engine: Engine, model: type[Any]) -> int:
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(model)) or 0


def stored_files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file()] if root.exists() else []


def assert_error(response: Response, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    error: dict[str, Any] = response.json()["error"]
    assert error["code"] == code
    assert error["request_id"] == response.headers["X-Request-ID"]
    return error


class TestUpload:
    def test_stores_artifact_record_job_and_audit_event(
        self, api_client: TestClient, db_engine: Engine, storage_root: Path
    ) -> None:
        data = receipt_files.pdf("happy-path")

        response = upload(api_client, EMPLOYEE_A, data)

        assert response.status_code == 202, response.text
        body = response.json()
        assert body["status"] == "PENDING"
        assert body["exact_duplicate_detected"] is False
        receipt_id = uuid.UUID(body["receipt_id"])

        with Session(db_engine) as session:
            receipt = session.get(Receipt, receipt_id)
            assert receipt is not None
            assert receipt.organization_id == EMPLOYEE_A.identity.organization_id
            assert receipt.owner_user_id == EMPLOYEE_A.identity.user_id
            assert receipt.sha256 == hashlib.sha256(data).hexdigest()
            assert receipt.size_bytes == len(data)
            assert receipt.content_type == "application/pdf"
            assert receipt.upload_status == "STORED"
            # Key is server-generated and org-scoped; never the client filename.
            assert receipt.object_key == (
                f"organizations/{receipt.organization_id}/receipts/{receipt.id}"
            )

            job = session.get(ProcessingJob, uuid.UUID(body["processing_job_id"]))
            assert job is not None
            assert (job.job_type, job.entity_id, job.status, job.attempt_count) == (
                "RECEIPT_EXTRACTION",
                receipt_id,
                "PENDING",
                0,
            )

            events = session.scalars(select(AuditEvent)).all()
            assert len(events) == 1
            event = events[0]
            assert (event.action, event.entity_type, event.entity_id) == (
                "RECEIPT_UPLOADED",
                "RECEIPT",
                receipt_id,
            )
            assert (event.actor_type, event.actor_id) == ("USER", EMPLOYEE_A.identity.user_id)
            assert event.request_id == response.headers["X-Request-ID"]
            assert event.event_metadata == {
                "content_type": "application/pdf",
                "size_bytes": len(data),
                "sha256": receipt.sha256,
                "processing_job_id": body["processing_job_id"],
                "idempotency_key_supplied": False,
                "exact_duplicate_of": [],
            }

        files = stored_files(storage_root)
        assert len(files) == 1
        assert files[0].read_bytes() == data

    def test_audit_metadata_excludes_filename(
        self, api_client: TestClient, db_engine: Engine
    ) -> None:
        upload(api_client, EMPLOYEE_A, receipt_files.pdf(), filename="jane-doe-medical.pdf")
        with Session(db_engine) as session:
            event = session.scalars(select(AuditEvent)).one()
        assert "jane-doe" not in str(event.event_metadata)

    @pytest.mark.parametrize(
        ("data", "filename", "content_type"),
        [
            (receipt_files.jpeg(), "r.jpg", "image/jpeg"),
            (receipt_files.png(), "r.png", "image/png"),
            (receipt_files.pdf(), "r.pdf", "application/octet-stream"),
        ],
    )
    def test_accepts_each_supported_type(
        self, api_client: TestClient, data: bytes, filename: str, content_type: str
    ) -> None:
        response = upload(
            api_client, EMPLOYEE_A, data, filename=filename, content_type=content_type
        )
        assert response.status_code == 202, response.text


class TestInvalidFiles:
    def test_unsupported_type_is_rejected_and_nothing_stored(
        self, api_client: TestClient, db_engine: Engine, storage_root: Path
    ) -> None:
        response = upload(
            api_client, EMPLOYEE_A, b"GIF89a fake", filename="r.gif", content_type="image/gif"
        )

        assert_error(response, 415, "UNSUPPORTED_RECEIPT_TYPE")
        assert count(db_engine, Receipt) == 0
        assert stored_files(storage_root) == []

    def test_executable_renamed_to_pdf_is_rejected(self, api_client: TestClient) -> None:
        response = upload(api_client, EMPLOYEE_A, b"MZ\x90\x00 not a receipt")
        assert_error(response, 415, "UNSUPPORTED_RECEIPT_TYPE")

    def test_content_type_mismatch_is_rejected(self, api_client: TestClient) -> None:
        response = upload(
            api_client, EMPLOYEE_A, receipt_files.png(), filename="r.png", content_type="image/jpeg"
        )
        error = assert_error(response, 415, "UNSUPPORTED_RECEIPT_TYPE")
        assert error["details"] == {"declared": "image/jpeg", "detected": "image/png"}

    def test_empty_file_is_rejected(self, api_client: TestClient, db_engine: Engine) -> None:
        response = upload(api_client, EMPLOYEE_A, b"")
        assert_error(response, 422, "EMPTY_RECEIPT")
        assert count(db_engine, Receipt) == 0

    def test_oversized_file_is_rejected_and_nothing_stored(
        self, api_client: TestClient, db_engine: Engine, storage_root: Path
    ) -> None:
        too_big = receipt_files.pdf() + b"0" * (64 * 1024)  # api_settings caps at 64 KiB

        response = upload(api_client, EMPLOYEE_A, too_big)

        error = assert_error(response, 413, "RECEIPT_TOO_LARGE")
        assert error["details"] == {"max_bytes": 64 * 1024}
        assert count(db_engine, Receipt) == 0
        assert stored_files(storage_root) == []

    def test_missing_file_field_is_validation_error(self, api_client: TestClient) -> None:
        response = api_client.post(UPLOAD_URL, headers=EMPLOYEE_A.headers)
        error = assert_error(response, 422, "VALIDATION_ERROR")
        assert error["details"]["errors"][0]["loc"] == ["body", "file"]

    @pytest.mark.parametrize("key", ["has space", "x" * 129, "semi;colon", "slash/key"])
    def test_malformed_idempotency_key_is_rejected(
        self, api_client: TestClient, db_engine: Engine, key: str
    ) -> None:
        response = api_client.post(
            UPLOAD_URL,
            files={"file": ("r.pdf", receipt_files.pdf(), "application/pdf")},
            headers={**EMPLOYEE_A.headers, "Idempotency-Key": key},
        )
        error = assert_error(response, 422, "VALIDATION_ERROR")
        # Rejected values are not echoed back.
        assert key not in response.text
        assert error["details"]["errors"][0]["loc"] == ["header", "Idempotency-Key"]
        assert count(db_engine, Receipt) == 0


class TestIdempotency:
    def test_retry_with_same_key_returns_original_result_without_new_writes(
        self, api_client: TestClient, db_engine: Engine, storage_root: Path
    ) -> None:
        data = receipt_files.pdf("retry")

        first = upload(api_client, EMPLOYEE_A, data, idempotency_key="upload-123")
        second = upload(api_client, EMPLOYEE_A, data, idempotency_key="upload-123")

        assert first.status_code == second.status_code == 202
        assert first.json() == second.json()
        assert count(db_engine, Receipt) == 1
        assert count(db_engine, ProcessingJob) == 1
        assert count(db_engine, AuditEvent) == 1
        assert len(stored_files(storage_root)) == 1

    def test_replay_reports_original_duplicate_flag(self, api_client: TestClient) -> None:
        data = receipt_files.pdf("dup-replay")
        upload(api_client, EMPLOYEE_A, data)
        first = upload(api_client, EMPLOYEE_A, data, idempotency_key="k1")
        # A later identical upload must not change what replaying k1 reports.
        upload(api_client, EMPLOYEE_A, data)
        replay = upload(api_client, EMPLOYEE_A, data, idempotency_key="k1")

        assert first.json()["exact_duplicate_detected"] is True
        assert replay.json() == first.json()

    def test_same_key_with_different_file_is_conflict(
        self, api_client: TestClient, db_engine: Engine, storage_root: Path
    ) -> None:
        upload(api_client, EMPLOYEE_A, receipt_files.pdf("one"), idempotency_key="k")

        response = upload(api_client, EMPLOYEE_A, receipt_files.pdf("two"), idempotency_key="k")

        assert_error(response, 409, "IDEMPOTENCY_KEY_REUSED")
        assert count(db_engine, Receipt) == 1
        assert len(stored_files(storage_root)) == 1

    def test_keys_are_scoped_per_user(self, api_client: TestClient, db_engine: Engine) -> None:
        data = receipt_files.pdf("shared-key")

        mine = upload(api_client, EMPLOYEE_A, data, idempotency_key="same-key")
        theirs = upload(api_client, EMPLOYEE_A2, data, idempotency_key="same-key")
        other_org = upload(api_client, EMPLOYEE_B, data, idempotency_key="same-key")

        ids = {r.json()["receipt_id"] for r in (mine, theirs, other_org)}
        assert len(ids) == 3
        assert count(db_engine, Receipt) == 3

    def test_without_key_each_upload_creates_a_receipt(
        self, api_client: TestClient, db_engine: Engine
    ) -> None:
        data = receipt_files.pdf("no-key")
        upload(api_client, EMPLOYEE_A, data)
        upload(api_client, EMPLOYEE_A, data)
        assert count(db_engine, Receipt) == 2


class TestExactDuplicateDetection:
    def test_same_content_in_same_org_is_flagged_not_rejected(
        self, api_client: TestClient, db_engine: Engine
    ) -> None:
        data = receipt_files.pdf("duplicate")

        first = upload(api_client, EMPLOYEE_A, data)
        second = upload(api_client, EMPLOYEE_A2, data)  # a colleague submits the same receipt

        assert first.json()["exact_duplicate_detected"] is False
        assert second.status_code == 202
        assert second.json()["exact_duplicate_detected"] is True
        with Session(db_engine) as session:
            event = session.scalars(
                select(AuditEvent).where(
                    AuditEvent.entity_id == uuid.UUID(second.json()["receipt_id"])
                )
            ).one()
        assert event.event_metadata["exact_duplicate_of"] == [first.json()["receipt_id"]]

    def test_same_content_in_other_org_is_not_flagged(self, api_client: TestClient) -> None:
        data = receipt_files.pdf("cross-org")
        upload(api_client, EMPLOYEE_A, data)

        response = upload(api_client, EMPLOYEE_B, data)

        assert response.json()["exact_duplicate_detected"] is False

    def test_different_content_is_not_flagged(self, api_client: TestClient) -> None:
        upload(api_client, EMPLOYEE_A, receipt_files.pdf("a"))
        response = upload(api_client, EMPLOYEE_A, receipt_files.pdf("b"))
        assert response.json()["exact_duplicate_detected"] is False


class TestAuthentication:
    @pytest.mark.parametrize(
        "headers",
        [
            {},
            {"Authorization": "Bearer "},
            {"Authorization": "Bearer not-a-real-token"},
            {"Authorization": f"Basic {EMPLOYEE_A.token}"},
            {"Authorization": EMPLOYEE_A.token},
        ],
    )
    def test_upload_requires_valid_bearer_token(
        self, api_client: TestClient, db_engine: Engine, headers: dict[str, str]
    ) -> None:
        response = api_client.post(
            UPLOAD_URL,
            files={"file": ("r.pdf", receipt_files.pdf(), "application/pdf")},
            headers=headers,
        )
        assert_error(response, 401, "AUTHENTICATION_REQUIRED")
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert count(db_engine, Receipt) == 0

    @pytest.mark.parametrize(
        "path", [f"/api/v1/receipts/{uuid.uuid4()}", f"/api/v1/processing-jobs/{uuid.uuid4()}"]
    )
    def test_reads_require_authentication(self, api_client: TestClient, path: str) -> None:
        assert_error(api_client.get(path), 401, "AUTHENTICATION_REQUIRED")


class TestAuthorization:
    def test_non_employee_cannot_upload(self, api_client: TestClient, db_engine: Engine) -> None:
        response = upload(api_client, APPROVER_ONLY_A, receipt_files.pdf())
        assert_error(response, 403, "FORBIDDEN")
        assert count(db_engine, Receipt) == 0

    def test_identity_comes_from_token_not_request(
        self, api_client: TestClient, db_engine: Engine
    ) -> None:
        # Client-supplied org/user hints must be ignored (SECURITY.md: never trust client IDs).
        response = api_client.post(
            UPLOAD_URL,
            files={"file": ("r.pdf", receipt_files.pdf(), "application/pdf")},
            data={
                "organization_id": str(EMPLOYEE_B.identity.organization_id),
                "owner_user_id": str(EMPLOYEE_B.identity.user_id),
            },
            headers={
                **EMPLOYEE_A.headers,
                "X-Organization-Id": str(EMPLOYEE_B.identity.organization_id),
            },
        )
        with Session(db_engine) as session:
            receipt = session.get(Receipt, uuid.UUID(response.json()["receipt_id"]))
        assert receipt is not None
        assert receipt.organization_id == EMPLOYEE_A.identity.organization_id
        assert receipt.owner_user_id == EMPLOYEE_A.identity.user_id

    @pytest.mark.parametrize("reader", [EMPLOYEE_A, FINANCE_A, AUDITOR_A])
    def test_owner_finance_and_auditor_can_read(
        self, api_client: TestClient, reader: TestIdentity
    ) -> None:
        data = receipt_files.pdf("readable")
        created = upload(api_client, EMPLOYEE_A, data).json()

        receipt = api_client.get(
            f"/api/v1/receipts/{created['receipt_id']}", headers=reader.headers
        )
        job = api_client.get(
            f"/api/v1/processing-jobs/{created['processing_job_id']}", headers=reader.headers
        )

        assert receipt.status_code == 200, receipt.text
        assert receipt.json()["sha256"] == hashlib.sha256(data).hexdigest()
        assert receipt.json()["owner_user_id"] == str(EMPLOYEE_A.identity.user_id)
        assert receipt.json()["processing"]["job_id"] == created["processing_job_id"]
        assert job.status_code == 200
        assert job.json() == {
            "job_id": created["processing_job_id"],
            "job_type": "RECEIPT_EXTRACTION",
            "status": "PENDING",
            "attempt_count": 0,
            "last_error_code": None,
        }

    @pytest.mark.parametrize("reader", [EMPLOYEE_A2, APPROVER_ONLY_A, EMPLOYEE_B, FINANCE_B])
    def test_others_get_not_found_indistinguishable_from_missing(
        self, api_client: TestClient, reader: TestIdentity
    ) -> None:
        created = upload(api_client, EMPLOYEE_A, receipt_files.pdf("private")).json()

        for path, missing_path in (
            (f"/api/v1/receipts/{created['receipt_id']}", f"/api/v1/receipts/{uuid.uuid4()}"),
            (
                f"/api/v1/processing-jobs/{created['processing_job_id']}",
                f"/api/v1/processing-jobs/{uuid.uuid4()}",
            ),
        ):
            denied = api_client.get(path, headers=reader.headers)
            missing = api_client.get(missing_path, headers=reader.headers)
            assert_error(denied, 404, "NOT_FOUND")
            assert denied.json()["error"]["message"] == missing.json()["error"]["message"]

    def test_invalid_receipt_id_is_validation_error(self, api_client: TestClient) -> None:
        response = api_client.get("/api/v1/receipts/not-a-uuid", headers=EMPLOYEE_A.headers)
        assert_error(response, 422, "VALIDATION_ERROR")
