"""Endpoints added for the web UI (Phase 7, ADR-018): the caller's identity, the draft list,
the receipt file, and assigned approvers' read access to the evidence."""

import hashlib
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.persistence.models import Receipt
from tests.conftest import (
    ADMIN_A,
    APPROVER_A2,
    APPROVER_ONLY_A,
    AUDITOR_A,
    EMPLOYEE_A,
    EMPLOYEE_A2,
    EMPLOYEE_B,
    FINANCE_A,
    TestIdentity,
)
from tests.fixtures import receipt_files
from tests.fixtures.drafts import ClaimHarness, FakeClock

pytestmark = pytest.mark.postgres


@pytest.fixture
def h(api_client: TestClient, db_engine: Engine, storage_root: Path) -> Iterator[ClaimHarness]:
    harness = ClaimHarness(api_client, db_engine, storage_root, FakeClock())
    harness.categories = harness.setup()
    assert harness.assign(EMPLOYEE_A, APPROVER_ONLY_A).status_code == 200
    yield harness


def test_me(api_client: TestClient) -> None:
    body = api_client.get("/api/v1/me", headers=FINANCE_A.headers).json()
    assert body == {
        "user_id": str(FINANCE_A.identity.user_id),
        "organization_id": str(FINANCE_A.identity.organization_id),
        "organization_name": None,
        "roles": ["EMPLOYEE", "FINANCE"],
        # Development tokens have no user record (ADR-007, ADR-020).
        "email": None,
        "display_name": None,
        "has_password": False,
        "identities": [],
        "auth": "DEV_TOKEN",
    }
    assert api_client.get("/api/v1/me").status_code == 401


class TestDraftList:
    def test_scopes(self, h: ClaimHarness) -> None:
        mine = h.extract()
        theirs = h.extract(who=EMPLOYEE_A2)

        def ids(who: TestIdentity, query: str = "") -> list[str]:
            response = h.client.get(f"/api/v1/expense-drafts{query}", headers=who.headers)
            assert response.status_code == 200, response.text
            return [row["draft_id"] for row in response.json()]

        assert ids(EMPLOYEE_A) == [str(mine)]
        assert ids(FINANCE_A) == [str(theirs), str(mine)]  # newest first
        assert ids(FINANCE_A, f"?employee_user_id={EMPLOYEE_A.identity.user_id}") == [str(mine)]
        assert ids(EMPLOYEE_B) == []
        forbidden = h.client.get(
            f"/api/v1/expense-drafts?employee_user_id={EMPLOYEE_A2.identity.user_id}",
            headers=EMPLOYEE_A.headers,
        )
        assert forbidden.status_code == 403


class TestReceiptContent:
    def test_owner_gets_the_exact_bytes_with_safe_headers(self, h: ClaimHarness) -> None:
        content = receipt_files.pdf("ui-content")
        response = h.client.post(
            "/api/v1/receipts",
            files={"file": ("r.pdf", content, "application/pdf")},
            headers=EMPLOYEE_A.headers,
        )
        receipt_id = response.json()["receipt_id"]

        served = h.client.get(f"/api/v1/receipts/{receipt_id}/content", headers=EMPLOYEE_A.headers)

        assert served.status_code == 200
        assert served.content == content
        assert served.headers["content-type"] == "application/pdf"
        assert served.headers["x-content-type-options"] == "nosniff"
        assert served.headers["cache-control"] == "private, no-store"
        assert served.headers["content-security-policy"].startswith("sandbox")
        assert served.headers["content-disposition"] == (
            f'inline; filename="receipt-{receipt_id}.pdf"'
        )

    def test_others_get_not_found(self, h: ClaimHarness) -> None:
        draft_id = h.extract()
        receipt_id = h.draft(draft_id)["receipt_id"]
        url = f"/api/v1/receipts/{receipt_id}/content"
        for who in (FINANCE_A, AUDITOR_A, ADMIN_A):
            assert h.client.get(url, headers=who.headers).status_code == 200
        for who in (EMPLOYEE_A2, APPROVER_ONLY_A, EMPLOYEE_B):
            assert h.client.get(url, headers=who.headers).status_code == 404

    def test_tampered_file_is_never_served(self, h: ClaimHarness, storage_root: Path) -> None:
        draft_id = h.extract()
        receipt_id = h.draft(draft_id)["receipt_id"]
        with Session(h.engine) as session:
            receipt = session.scalar(select(Receipt).where(Receipt.id == uuid.UUID(receipt_id)))
            assert receipt is not None
            path = storage_root / receipt.object_key
        path.write_bytes(b"%PDF-1.4 something else")
        assert hashlib.sha256(path.read_bytes()).hexdigest() != receipt.sha256

        response = h.client.get(
            f"/api/v1/receipts/{receipt_id}/content", headers=EMPLOYEE_A.headers
        )

        assert (response.status_code, response.json()["error"]["code"]) == (
            503,
            "STORAGE_UNAVAILABLE",
        )


class TestApproverEvidence:
    def test_assigned_approver_reads_receipt_extraction_and_draft(self, h: ClaimHarness) -> None:
        claim = h.submitted()
        [item] = claim["items"]
        receipt_id, draft_id = item["receipt_id"], item["draft_id"]
        reads = [
            f"/api/v1/receipts/{receipt_id}",
            f"/api/v1/receipts/{receipt_id}/content",
            f"/api/v1/receipts/{receipt_id}/extraction",
            f"/api/v1/expense-drafts/{draft_id}",
            f"/api/v1/expense-drafts/{draft_id}/assessment",
        ]
        for url in reads:
            assert h.client.get(url, headers=APPROVER_ONLY_A.headers).status_code == 200, url
            # An approver who was never assigned sees nothing.
            assert h.client.get(url, headers=APPROVER_A2.headers).status_code == 404, url

    def test_read_access_is_not_write_access(self, h: ClaimHarness) -> None:
        claim = h.submitted()
        draft_id = uuid.UUID(claim["items"][0]["draft_id"])
        assert h.patch(draft_id, {"project_code": "X"}, APPROVER_ONLY_A).status_code == 403
        assert h.assess(draft_id, APPROVER_ONLY_A).status_code == 403

    def test_reassigned_approver_keeps_read_access(self, h: ClaimHarness) -> None:
        claim = h.submitted()
        h.assign(EMPLOYEE_A, APPROVER_A2)
        url = f"/api/v1/receipts/{claim['items'][0]['receipt_id']}/content"
        for who in (APPROVER_ONLY_A, APPROVER_A2):
            assert h.client.get(url, headers=who.headers).status_code == 200
