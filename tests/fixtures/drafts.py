"""Drives the API and the job runners against one database (scripted providers only)."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.ai.categorizer import ExpenseCategorizer
from app.ai.extractor import ReceiptExtractor
from app.domain.expenses.categories import DEFAULT_CATEGORIZATION
from app.domain.processing.jobs import JobType
from app.domain.receipts.extraction import DEFAULT_EXTRACTION_VALIDATION
from app.integrations.storage.local import LocalFileStorage
from app.persistence.db import create_session_factory
from app.persistence.models import (
    AuditEvent,
    ExpenseDraftRevision,
    NotificationOutbox,
    ProcessingJob,
)
from app.services.categorization import CategorizationJobPolicy, ExpenseCategorizationJobRunner
from app.services.extraction import ExtractionJobPolicy, JobOutcome, ReceiptExtractionJobRunner
from app.services.notifications import NotificationDispatcher, NotificationPolicy
from tests.conftest import ADMIN_A, EMPLOYEE_A, TestIdentity
from tests.fixtures import receipt_files
from tests.fixtures.ai import (
    CategorizationStep,
    ScriptedCategorizationProvider,
    ScriptedProvider,
    valid_output,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC) + timedelta(seconds=1)

    def __call__(self) -> datetime:
        return self.now


class Harness:
    """Drives the API and both job runners against one database."""

    def __init__(
        self, client: TestClient, engine: Engine, storage_root: Path, clock: FakeClock
    ) -> None:
        self.client = client
        self.engine = engine
        self.storage_root = storage_root
        self.clock = clock

    def extract(
        self,
        output: dict[str, Any] | None = None,
        who: TestIdentity = EMPLOYEE_A,
        *,
        file_variant: str | None = None,
    ) -> uuid.UUID:
        """Upload a receipt, run extraction, return the draft ID. The same `file_variant`
        uploads byte-identical files."""
        content = receipt_files.pdf(file_variant or uuid.uuid4().hex)
        response = self.client.post(
            "/api/v1/receipts",
            files={"file": ("r.pdf", content, "application/pdf")},
            headers=who.headers,
        )
        assert response.status_code == 202, response.text
        receipt_id = response.json()["receipt_id"]
        runner = ReceiptExtractionJobRunner(
            session_factory=create_session_factory(self.engine),
            storage=LocalFileStorage(self.storage_root),
            extractor=ReceiptExtractor(ScriptedProvider([output or valid_output()])),
            policy=ExtractionJobPolicy(3, 30, 600, DEFAULT_EXTRACTION_VALIDATION),
            clock=self.clock,
        )
        result = runner.run_next()
        assert result is not None and result.outcome is JobOutcome.SUCCEEDED
        receipt = self.client.get(f"/api/v1/receipts/{receipt_id}", headers=who.headers).json()
        return uuid.UUID(receipt["expense_draft_id"])

    def categorizer(
        self, steps: list[CategorizationStep], *, max_attempts: int = 3
    ) -> tuple[ExpenseCategorizationJobRunner, ScriptedCategorizationProvider]:
        provider = ScriptedCategorizationProvider(steps)
        runner = ExpenseCategorizationJobRunner(
            session_factory=create_session_factory(self.engine),
            categorizer=ExpenseCategorizer(provider),
            policy=CategorizationJobPolicy(max_attempts, 30, 600, DEFAULT_CATEGORIZATION),
            clock=self.clock,
        )
        return runner, provider

    def category(self, code: str = "MEALS", who: TestIdentity = ADMIN_A) -> uuid.UUID:
        response = self.client.post(
            "/api/v1/expense-categories",
            json={"code": code, "name": code.title(), "description": f"{code} expenses"},
            headers=who.headers,
        )
        assert response.status_code == 201, response.text
        return uuid.UUID(response.json()["category_id"])

    def mapping(self, merchant: str, category_id: uuid.UUID) -> None:
        response = self.client.post(
            "/api/v1/merchant-category-mappings",
            json={"merchant": merchant, "category_id": str(category_id)},
            headers=ADMIN_A.headers,
        )
        assert response.status_code == 201, response.text

    def get(self, draft_id: uuid.UUID, who: TestIdentity = EMPLOYEE_A) -> Response:
        response: Response = self.client.get(
            f"/api/v1/expense-drafts/{draft_id}", headers=who.headers
        )
        return response

    def draft(self, draft_id: uuid.UUID) -> dict[str, Any]:
        response = self.get(draft_id)
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        return body

    def patch(
        self, draft_id: uuid.UUID, body: dict[str, Any], who: TestIdentity = EMPLOYEE_A
    ) -> Response:
        response: Response = self.client.patch(
            f"/api/v1/expense-drafts/{draft_id}", json=body, headers=who.headers
        )
        return response

    def job(self, draft_id: uuid.UUID) -> ProcessingJob | None:
        with Session(self.engine) as session:
            return session.scalar(
                select(ProcessingJob).where(
                    ProcessingJob.entity_id == draft_id,
                    ProcessingJob.job_type == JobType.EXPENSE_CATEGORIZATION,
                )
            )

    def revisions(self, draft_id: uuid.UUID) -> list[ExpenseDraftRevision]:
        with Session(self.engine) as session:
            return list(
                session.scalars(
                    select(ExpenseDraftRevision)
                    .where(ExpenseDraftRevision.draft_id == draft_id)
                    .order_by(ExpenseDraftRevision.version)
                )
            )

    def events(self, draft_id: uuid.UUID) -> list[AuditEvent]:
        with Session(self.engine) as session:
            return list(
                session.scalars(
                    select(AuditEvent)
                    .where(AuditEvent.entity_id == draft_id)
                    .order_by(AuditEvent.created_at, AuditEvent.id)
                )
            )


class AssessmentHarness(Harness):
    def setup(self) -> dict[str, uuid.UUID]:
        return {code: self.category(code) for code in ("MEALS", "GIFTS")}

    def policy(self, *rules: dict[str, Any], name: str = "Default") -> str:
        response = self.client.post(
            "/api/v1/policy-sets",
            json={"name": name, "rules": list(rules)},
            headers=ADMIN_A.headers,
        )
        assert response.status_code == 201, response.text
        set_id: str = response.json()["policy_set_id"]
        activated = self.client.post(
            f"/api/v1/policy-sets/{set_id}/activate", headers=ADMIN_A.headers
        )
        assert activated.status_code == 200, activated.text
        return set_id

    def ready_draft(
        self,
        category_id: uuid.UUID,
        who: TestIdentity = EMPLOYEE_A,
        output: dict[str, Any] | None = None,
        **extract: Any,
    ) -> uuid.UUID:
        draft_id = self.extract(output, who, **extract)
        response = self.patch(
            draft_id,
            {"category_id": str(category_id), "business_purpose": "Client lunch"},
            who,
        )
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "READY", response.json()["issues"]
        return draft_id

    def assess(self, draft_id: uuid.UUID, who: TestIdentity = EMPLOYEE_A) -> Response:
        response: Response = self.client.post(
            f"/api/v1/expense-drafts/{draft_id}/assessments", headers=who.headers
        )
        return response

    def assessed(self, draft_id: uuid.UUID, who: TestIdentity = EMPLOYEE_A) -> dict[str, Any]:
        response = self.assess(draft_id, who)
        assert response.status_code == 201, response.text
        body: dict[str, Any] = response.json()
        return body

    def latest(self, draft_id: uuid.UUID, who: TestIdentity = EMPLOYEE_A) -> Response:
        response: Response = self.client.get(
            f"/api/v1/expense-drafts/{draft_id}/assessment", headers=who.headers
        )
        return response


ZELLE: dict[str, Any] = {"method": "ZELLE", "zelle_account": "alex@example.com"}
CHECK: dict[str, Any] = {
    "method": "CHECK",
    "check_payable_to": "Alex Example",
    "mailing_address": {
        "line1": "1 Main St",
        "line2": "Apt 2",
        "city": "Springfield",
        "state": "IL",
        "postal_code": "62701",
    },
}


class ClaimHarness(AssessmentHarness):
    categories: dict[str, uuid.UUID]

    def dispatcher(self, notifier: Any, policy: NotificationPolicy | None = None) -> Any:
        # Outbox rows are stamped with the real clock; start the fake one just after them.
        self.clock.now = datetime.now(UTC) + timedelta(seconds=1)
        return NotificationDispatcher(
            create_session_factory(self.engine),
            notifier,
            policy or NotificationPolicy(),
            clock=self.clock,
        )

    def assign(
        self, employee: TestIdentity, approver: TestIdentity, who: TestIdentity = ADMIN_A
    ) -> Response:
        response: Response = self.client.put(
            f"/api/v1/approver-assignments/{employee.identity.user_id}",
            json={"approver_user_id": str(approver.identity.user_id)},
            headers=who.headers,
        )
        return response

    def report(
        self,
        title: str = "Client visit",
        who: TestIdentity = EMPLOYEE_A,
        reimbursement: dict[str, Any] | None = ZELLE,
    ) -> str:
        """A new DRAFT expense report; returns its ID."""
        body: dict[str, Any] = {"title": title}
        if reimbursement is not None:
            body["reimbursement"] = reimbursement
        response = self.client.post("/api/v1/claims", json=body, headers=who.headers)
        assert response.status_code == 201, response.text
        claim_id: str = response.json()["claim_id"]
        return claim_id

    def add(self, claim_id: str, draft_id: uuid.UUID, who: TestIdentity = EMPLOYEE_A) -> Response:
        response: Response = self.client.post(
            f"/api/v1/claims/{claim_id}/items",
            json={"draft_id": str(draft_id)},
            headers=who.headers,
        )
        return response

    def submit_report(self, claim_id: str, who: TestIdentity = EMPLOYEE_A) -> Response:
        response: Response = self.client.post(
            f"/api/v1/claims/{claim_id}/submit", headers=who.headers
        )
        return response

    def submit(self, draft_id: uuid.UUID, who: TestIdentity = EMPLOYEE_A) -> Response:
        """Submit the report holding `draft_id`, putting it in a new one-expense report first
        if it is in none (the shape most tests need)."""
        draft = self.client.get(f"/api/v1/expense-drafts/{draft_id}", headers=who.headers)
        claim_id = draft.json().get("claim_id") if draft.status_code == 200 else None
        if claim_id is None:
            if draft.status_code != 200:
                return draft
            claim_id = self.report(who=who)
            added = self.add(claim_id, draft_id, who)
            if added.status_code != 200:
                return added
        return self.submit_report(claim_id, who)

    def submitted(
        self, category: str = "MEALS", who: TestIdentity = EMPLOYEE_A, **kw: Any
    ) -> dict[str, Any]:
        draft_id = self.ready_draft(self.categories[category], who, **kw)
        response = self.submit(draft_id, who)
        assert response.status_code == 201, response.text
        body: dict[str, Any] = response.json()
        return body

    def act(
        self,
        request_id: str,
        action: str,
        who: TestIdentity,
        body: dict[str, Any] | None = None,
    ) -> Response:
        if body is None:
            body = {"reject": {"reason_code": "NOT_BUSINESS_RELATED"}}.get(action, {})
            if action == "request-info":
                body = {"question": "Which client was this for?"}
        response: Response = self.client.post(
            f"/api/v1/approval-requests/{request_id}/{action}", json=body, headers=who.headers
        )
        return response

    def claim(self, claim_id: str, who: TestIdentity = EMPLOYEE_A) -> Response:
        response: Response = self.client.get(f"/api/v1/claims/{claim_id}", headers=who.headers)
        return response

    def inbox(self, who: TestIdentity) -> list[dict[str, Any]]:
        response = self.client.get("/api/v1/approvals/inbox", headers=who.headers)
        assert response.status_code == 200, response.text
        items: list[dict[str, Any]] = response.json()
        return items

    def count(self, model: type[Any]) -> int:
        with Session(self.engine) as session:
            return int(session.scalar(select(func.count()).select_from(model)) or 0)

    def outbox(self) -> list[NotificationOutbox]:
        with Session(self.engine) as session:
            return list(
                session.scalars(
                    select(NotificationOutbox).order_by(
                        NotificationOutbox.created_at, NotificationOutbox.id
                    )
                )
            )

    def claim_events(self, claim_id: str) -> list[AuditEvent]:
        with Session(self.engine) as session:
            return list(
                session.scalars(
                    select(AuditEvent)
                    .where(AuditEvent.entity_id == uuid.UUID(claim_id))
                    .order_by(AuditEvent.created_at, AuditEvent.id)
                )
            )
