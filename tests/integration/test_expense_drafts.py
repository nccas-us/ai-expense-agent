"""Expense drafts end to end against PostgreSQL: creation by the extraction worker, merchant
mapping, AI categorization jobs, employee corrections and their evidence. Scripted providers
only (no network)."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.ai.categorizer import ExpenseCategorizer
from app.ai.extractor import ReceiptExtractor
from app.domain.errors import AIProviderUnavailable
from app.domain.expenses.categories import DEFAULT_CATEGORIZATION
from app.domain.processing.jobs import JobErrorCode, JobStatus, JobType
from app.domain.receipts.extraction import DEFAULT_EXTRACTION_VALIDATION
from app.integrations.storage.local import LocalFileStorage
from app.persistence.db import create_session_factory
from app.persistence.models import (
    AuditEvent,
    CategoryRecommendation,
    ExpenseDraft,
    ExpenseDraftRevision,
    ProcessingJob,
    ReceiptExtraction,
)
from app.services.categorization import CategorizationJobPolicy, ExpenseCategorizationJobRunner
from app.services.expense_drafts import DraftEngine
from app.services.extraction import ExtractionJobPolicy, JobOutcome, ReceiptExtractionJobRunner
from tests.conftest import (
    ADMIN_A,
    ADMIN_B,
    AUDITOR_A,
    EMPLOYEE_A,
    EMPLOYEE_A2,
    EMPLOYEE_B,
    FINANCE_A,
    TestIdentity,
)
from tests.fixtures import receipt_files
from tests.fixtures.ai import (
    CategorizationStep,
    ScriptedCategorizationProvider,
    ScriptedProvider,
    category_output,
    valid_output,
)

pytestmark = pytest.mark.postgres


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
        self, output: dict[str, Any] | None = None, who: TestIdentity = EMPLOYEE_A
    ) -> uuid.UUID:
        """Upload a receipt, run extraction, return the draft ID."""
        response = self.client.post(
            "/api/v1/receipts",
            files={"file": ("r.pdf", receipt_files.pdf(uuid.uuid4().hex), "application/pdf")},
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


@pytest.fixture
def h(api_client: TestClient, db_engine: Engine, storage_root: Path) -> Harness:
    return Harness(api_client, db_engine, storage_root, FakeClock())


def issue_codes(body: dict[str, Any]) -> set[tuple[str, str | None]]:
    return {(issue["code"], issue["field"]) for issue in body["issues"]}


def low_confidence_date_output() -> dict[str, Any]:
    confidence = dict(valid_output()["confidence"], transaction_date=0.62)
    return valid_output(confidence=confidence)


class TestDraftCreation:
    def test_extraction_creates_a_prefilled_draft(self, h: Harness) -> None:
        draft_id = h.extract()

        body = h.draft(draft_id)
        assert body["merchant"] == "Acme Bistro"
        assert body["transaction_date"] == "2026-10-10"
        assert body["amount"] == {"amount": "48.27", "currency": "USD"}
        assert body["field_sources"] == {
            "merchant": "EXTRACTION",
            "transaction_date": "EXTRACTION",
            "amount": "EXTRACTION",
        }
        assert (body["version"], body["status"]) == (1, "NEEDS_INFO")
        assert issue_codes(body) == {
            ("MISSING_REQUIRED_FIELD", "category"),
            ("MISSING_REQUIRED_FIELD", "business_purpose"),
        }
        # No categories configured: nothing to recommend, no AI job.
        assert (body["category_id"], body["category_recommendation"]) == (None, None)
        assert body["categorization_status"] is None
        assert h.job(draft_id) is None

        [revision] = h.revisions(draft_id)
        assert (revision.version, revision.actor_type, revision.actor_id) == (1, "SYSTEM", None)
        [created] = h.events(draft_id)
        assert created.action == "EXPENSE_DRAFT_CREATED"
        assert "Acme" not in json.dumps(created.event_metadata)  # IDs and codes only

    def test_extraction_warnings_stay_until_confirmed(self, h: Harness) -> None:
        draft_id = h.extract(low_confidence_date_output())
        assert ("LOW_CONFIDENCE", "transaction_date") in issue_codes(h.draft(draft_id))

    def test_missing_total_leaves_amount_empty(self, h: Harness) -> None:
        draft_id = h.extract(valid_output(total=None, tax=None, tip=None))
        body = h.draft(draft_id)
        assert body["amount"] is None
        assert ("MISSING_REQUIRED_FIELD", "amount") in issue_codes(body)

    def test_re_extraction_never_replaces_the_draft(self, h: Harness) -> None:
        draft_id = h.extract()
        h.patch(draft_id, {"business_purpose": "Client lunch"})
        with Session(h.engine) as session:
            extraction = session.scalars(select(ReceiptExtraction)).one()
            again = DraftEngine(session).create_from_extraction(
                extraction, EMPLOYEE_A.identity.user_id, h.clock()
            )
            assert again is None
        assert h.draft(draft_id)["business_purpose"] == "Client lunch"

    def test_receipt_links_to_its_draft_only_after_extraction(self, h: Harness) -> None:
        response = h.client.post(
            "/api/v1/receipts",
            files={"file": ("r.pdf", receipt_files.pdf("pending"), "application/pdf")},
            headers=EMPLOYEE_A.headers,
        )
        receipt_id = response.json()["receipt_id"]
        receipt = h.client.get(f"/api/v1/receipts/{receipt_id}", headers=EMPLOYEE_A.headers)
        assert receipt.json()["expense_draft_id"] is None


class TestMerchantMapping:
    def test_mapping_prefills_category_without_ai(self, h: Harness) -> None:
        meals = h.category("MEALS")
        h.category("TRAVEL")
        h.mapping("ACME BISTRO", meals)

        draft_id = h.extract()

        body = h.draft(draft_id)
        assert (body["category_id"], body["category_source"]) == (str(meals), "MERCHANT_MAPPING")
        recommendation = body["category_recommendation"]
        assert recommendation["source"] == "MERCHANT_MAPPING"
        assert (recommendation["applied"], recommendation["draft_version"]) == (True, 1)
        assert recommendation["provider"] is None
        assert h.job(draft_id) is None  # deterministic match: the AI is never asked
        # Same transaction, so possibly the same timestamp: compare unordered.
        actions = sorted(e.action for e in h.events(draft_id))
        assert actions == ["EXPENSE_CATEGORY_RECOMMENDED", "EXPENSE_DRAFT_CREATED"]

    def test_mapping_to_inactive_category_falls_back_to_ai(self, h: Harness) -> None:
        meals = h.category("MEALS")
        h.category("TRAVEL")
        h.mapping("Acme Bistro", meals)
        h.client.patch(
            f"/api/v1/expense-categories/{meals}",
            json={"active": False},
            headers=ADMIN_A.headers,
        )

        draft_id = h.extract()

        assert h.draft(draft_id)["category_id"] is None
        job = h.job(draft_id)
        assert job is not None and job.status == JobStatus.PENDING

    def test_merchant_correction_applies_the_matching_mapping(self, h: Harness) -> None:
        h.category("MEALS")
        travel = h.category("TRAVEL")
        h.mapping("Skyways Airlines", travel)
        draft_id = h.extract()

        response = h.patch(draft_id, {"merchant": "SKYWAYS AIRLINES"})

        body = response.json()
        assert (body["category_id"], body["category_source"]) == (str(travel), "MERCHANT_MAPPING")
        assert body["category_recommendation"]["draft_version"] == 2


class TestAICategorization:
    def test_confident_recommendation_prefills_the_category(self, h: Harness) -> None:
        meals = h.category("MEALS")
        h.category("TRAVEL")
        draft_id = h.extract()
        job = h.job(draft_id)
        assert job is not None
        assert (job.status, job.entity_version) == (JobStatus.PENDING, 1)
        assert h.draft(draft_id)["categorization_status"] == "PENDING"

        runner, provider = h.categorizer([category_output("MEALS", 0.93)])
        result = runner.run_next()

        assert result is not None and result.outcome is JobOutcome.SUCCEEDED
        body = h.draft(draft_id)
        assert (body["category_id"], body["category_source"]) == (str(meals), "AI")
        assert body["version"] == 2
        assert body["categorization_status"] == "SUCCEEDED"
        recommendation = body["category_recommendation"]
        assert recommendation["applied"] is True
        assert (recommendation["confidence"], recommendation["draft_version"]) == (0.93, 1)
        assert (recommendation["provider"], recommendation["model"]) == (
            "scripted",
            "scripted-model",
        )
        assert recommendation["prompt_version"] == "expense-categorization-v1"
        # The model saw the merchant, line items and offered codes, nothing about the employee.
        [prompt] = provider.calls
        assert "Acme Bistro" in prompt.user_text and "Pasta" in prompt.user_text
        assert str(EMPLOYEE_A.identity.user_id) not in prompt.user_text
        assert "48.27" not in prompt.user_text

        revision = h.revisions(draft_id)[-1]
        assert (revision.version, revision.actor_type, revision.changed_fields_json) == (
            2,
            "AI",
            ["category"],
        )
        recommended = h.events(draft_id)[-1]
        assert recommended.action == "EXPENSE_CATEGORY_RECOMMENDED"
        assert (recommended.actor_type, recommended.event_metadata["applied"]) == ("AI", True)

    def test_unsure_recommendation_is_shown_but_not_applied(self, h: Harness) -> None:
        meals = h.category("MEALS")
        draft_id = h.extract()
        runner, _ = h.categorizer([category_output("MEALS", 0.84)])  # just below 0.85

        runner.run_next()

        body = h.draft(draft_id)
        assert (body["category_id"], body["version"]) == (None, 1)
        recommendation = body["category_recommendation"]
        assert (recommendation["category_id"], recommendation["applied"]) == (str(meals), False)
        assert ("MISSING_REQUIRED_FIELD", "category") in issue_codes(body)

    def test_threshold_is_inclusive(self, h: Harness) -> None:
        h.category("MEALS")
        draft_id = h.extract()
        runner, _ = h.categorizer([category_output("MEALS", 0.85)])
        runner.run_next()
        assert h.draft(draft_id)["category_source"] == "AI"

    def test_no_fitting_category_is_recorded(self, h: Harness) -> None:
        h.category("MEALS")
        draft_id = h.extract()
        runner, _ = h.categorizer([category_output(None, None)])
        runner.run_next()
        recommendation = h.draft(draft_id)["category_recommendation"]
        assert (recommendation["category_id"], recommendation["applied"]) == (None, False)

    def test_invented_category_is_retried_then_fails_without_touching_the_draft(
        self, h: Harness
    ) -> None:
        h.category("MEALS")
        draft_id = h.extract()
        runner, _ = h.categorizer([category_output("OFFICE_SUPPLIES", 0.99)], max_attempts=2)

        first = runner.run_next()
        assert first is not None and first.outcome is JobOutcome.RETRY_SCHEDULED
        assert first.error_code is JobErrorCode.AI_OUTPUT_INVALID
        h.clock.now += timedelta(seconds=31)
        second = runner.run_next()
        assert second is not None and second.outcome is JobOutcome.FAILED

        body = h.draft(draft_id)
        assert (body["category_id"], body["category_recommendation"]) == (None, None)
        assert body["categorization_status"] == "FAILED"
        failed = h.events(draft_id)[-1]
        assert failed.action == "EXPENSE_CATEGORIZATION_FAILED"
        assert failed.event_metadata["error_code"] == "AI_OUTPUT_INVALID"

    def test_provider_outage_is_retried(self, h: Harness) -> None:
        meals = h.category("MEALS")
        draft_id = h.extract()
        runner, _ = h.categorizer([AIProviderUnavailable("down"), category_output("MEALS", 0.95)])
        assert runner.run_next().outcome is JobOutcome.RETRY_SCHEDULED  # type: ignore[union-attr]
        h.clock.now += timedelta(seconds=31)
        assert runner.run_next().outcome is JobOutcome.SUCCEEDED  # type: ignore[union-attr]
        assert h.draft(draft_id)["category_id"] == str(meals)

    def test_employee_choice_is_never_replaced(self, h: Harness) -> None:
        h.category("MEALS")
        travel = h.category("TRAVEL")
        draft_id = h.extract()
        h.patch(draft_id, {"category_id": str(travel)})

        runner, _ = h.categorizer([category_output("MEALS", 0.99)])
        runner.run_next()

        body = h.draft(draft_id)
        assert (body["category_id"], body["category_source"]) == (str(travel), "EMPLOYEE")
        assert body["category_recommendation"]["applied"] is False

    def test_merchant_change_mid_call_discards_the_stale_result(self, h: Harness) -> None:
        meals = h.category("MEALS")
        travel = h.category("TRAVEL")
        draft_id = h.extract()

        def employee_edits_merchant(prompt: Any) -> dict[str, Any]:
            # While the model works on "Acme Bistro", the employee corrects the merchant.
            response = h.patch(draft_id, {"merchant": "Skyways Airlines"})
            assert response.status_code == 200, response.text
            return category_output("MEALS", 0.99)

        runner, provider = h.categorizer([employee_edits_merchant, category_output("TRAVEL", 0.97)])
        stale = runner.run_next()

        assert stale is not None and stale.outcome is JobOutcome.LEASE_LOST
        job = h.job(draft_id)
        assert job is not None
        assert (job.status, job.entity_version, job.attempt_count) == (JobStatus.PENDING, 2, 0)
        assert h.draft(draft_id)["category_id"] is None

        fresh = runner.run_next()

        assert fresh is not None and fresh.outcome is JobOutcome.SUCCEEDED
        assert "Skyways Airlines" in provider.calls[-1].user_text
        body = h.draft(draft_id)
        assert (body["category_id"], body["category_source"]) == (str(travel), "AI")
        assert body["category_recommendation"]["draft_version"] == 2
        assert str(meals) not in json.dumps(body)

    def test_merchant_change_replaces_an_ai_category(self, h: Harness) -> None:
        h.category("MEALS")
        draft_id = h.extract()
        runner, _ = h.categorizer([category_output("MEALS", 0.95)])
        runner.run_next()

        body = h.patch(draft_id, {"merchant": "Skyways Airlines"}).json()

        # The AI's category was for the old merchant: cleared and re-requested.
        assert (body["category_id"], body["categorization_status"]) == (None, "PENDING")
        assert h.revisions(draft_id)[-1].changed_fields_json == ["category", "merchant"]


class TestEmployeeCorrections:
    def test_completing_the_draft_makes_it_ready(self, h: Harness) -> None:
        meals = h.category("MEALS")
        draft_id = h.extract()

        response = h.patch(
            draft_id,
            {
                "category_id": str(meals),
                "business_purpose": "Lunch with Contoso about the rollout",
                "project_code": "CLIENT-101",
                "client_name": "Contoso",
            },
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["status"], body["issues"], body["version"]) == ("READY", [], 2)
        assert body["category_source"] == "EMPLOYEE"
        revision = h.revisions(draft_id)[-1]
        assert (revision.actor_type, revision.actor_id) == ("USER", EMPLOYEE_A.identity.user_id)
        assert revision.changed_fields_json == [
            "business_purpose",
            "category",
            "client_name",
            "project_code",
        ]
        assert revision.snapshot_json["business_purpose"] == "Lunch with Contoso about the rollout"
        updated = h.events(draft_id)[-1]
        assert updated.action == "EXPENSE_DRAFT_UPDATED"
        assert updated.event_metadata["material_change"] is True
        assert updated.request_id == response.headers["X-Request-ID"]
        # The audit trail names fields, never their values.
        assert "Contoso" not in json.dumps(updated.event_metadata)

    def test_confirming_a_value_clears_the_extraction_warning(self, h: Harness) -> None:
        draft_id = h.extract(low_confidence_date_output())

        body = h.patch(draft_id, {"transaction_date": "2026-10-10"}).json()

        assert body["transaction_date"] == "2026-10-10"
        assert body["field_sources"]["transaction_date"] == "EMPLOYEE"
        assert ("LOW_CONFIDENCE", "transaction_date") not in issue_codes(body)
        assert h.revisions(draft_id)[-1].changed_fields_json == ["transaction_date"]

    def test_correcting_the_amount(self, h: Harness) -> None:
        draft_id = h.extract()
        body = h.patch(draft_id, {"amount": {"amount": "1280", "currency": "JPY"}}).json()
        assert body["amount"] == {"amount": "1280", "currency": "JPY"}
        assert body["field_sources"]["amount"] == "EMPLOYEE"

    def test_identical_retry_is_a_no_op(self, h: Harness) -> None:
        draft_id = h.extract()
        first = h.patch(draft_id, {"business_purpose": "Client lunch"}).json()
        second = h.patch(draft_id, {"business_purpose": "Client lunch"}).json()
        assert first["version"] == second["version"] == 2
        assert len(h.revisions(draft_id)) == 2

    def test_null_clears_a_field(self, h: Harness) -> None:
        draft_id = h.extract()
        body = h.patch(draft_id, {"merchant": None}).json()
        assert body["merchant"] is None
        assert ("MISSING_REQUIRED_FIELD", "merchant") in issue_codes(body)

    def test_card_numbers_are_masked_in_free_text(self, h: Harness) -> None:
        draft_id = h.extract()
        body = h.patch(draft_id, {"business_purpose": "Paid with 4111 1111 1111 1111"}).json()
        assert body["business_purpose"] == "Paid with ****1111"

    @pytest.mark.parametrize(
        "patch",
        [
            {"amount": {"amount": 48.27, "currency": "USD"}},  # JSON number, not a string
            {"amount": {"amount": "48.27", "currency": "usd"}},
            {"amount": {"amount": "1.23456", "currency": "USD"}},
            {"transaction_date": "10/10/2026"},
            {"business_purpose": "x" * 501},
            {"status": "READY"},  # not editable
            {"version": 7},
        ],
    )
    def test_invalid_patches_are_rejected(self, h: Harness, patch: dict[str, Any]) -> None:
        draft_id = h.extract()
        response = h.patch(draft_id, patch)
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"
        assert h.draft(draft_id)["version"] == 1

    def test_inactive_or_foreign_category_is_rejected(self, h: Harness) -> None:
        inactive = h.category("MEALS")
        h.client.patch(
            f"/api/v1/expense-categories/{inactive}",
            json={"active": False},
            headers=ADMIN_A.headers,
        )
        foreign = h.category("TRAVEL", who=ADMIN_B)
        draft_id = h.extract()

        for category_id in (inactive, foreign, uuid.uuid4()):
            response = h.patch(draft_id, {"category_id": str(category_id)})
            assert response.status_code == 422, response.text
            assert response.json()["error"]["code"] == "INVALID_CATEGORY"


class TestAuthorization:
    def test_only_the_owner_can_edit(self, h: Harness) -> None:
        draft_id = h.extract()
        patch = {"business_purpose": "x"}

        # Same organization, can see the receipt but never edits someone else's draft.
        finance = h.patch(draft_id, patch, who=FINANCE_A)
        assert (finance.status_code, finance.json()["error"]["code"]) == (403, "FORBIDDEN")
        for outsider in (EMPLOYEE_A2, EMPLOYEE_B, ADMIN_B):
            response = h.patch(draft_id, patch, who=outsider)
            assert (response.status_code, response.json()["error"]["code"]) == (404, "NOT_FOUND")
        assert h.draft(draft_id)["version"] == 1

    @pytest.mark.parametrize(
        ("who", "status"),
        [
            (EMPLOYEE_A, 200),
            (FINANCE_A, 200),
            (AUDITOR_A, 200),
            (ADMIN_A, 200),
            (EMPLOYEE_A2, 404),
            (EMPLOYEE_B, 404),
        ],
    )
    def test_read_access_follows_the_receipt(
        self, h: Harness, who: TestIdentity, status: int
    ) -> None:
        draft_id = h.extract()
        assert h.get(draft_id, who=who).status_code == status

    def test_unknown_draft_is_not_found(self, h: Harness) -> None:
        response = h.get(uuid.uuid4())
        assert response.status_code == 404

    def test_requires_authentication(self, h: Harness) -> None:
        draft_id = h.extract()
        response = h.client.get(f"/api/v1/expense-drafts/{draft_id}")
        assert response.status_code == 401


class TestEvidenceIsImmutable:
    @pytest.mark.parametrize(
        "statement",
        [
            "UPDATE expense_draft_revisions SET version = 99",
            "DELETE FROM expense_draft_revisions",
            "UPDATE category_recommendations SET applied = false",
            "DELETE FROM category_recommendations",
        ],
    )
    def test_triggers_reject_mutation(self, h: Harness, statement: str) -> None:
        meals = h.category("MEALS")
        h.mapping("Acme Bistro", meals)
        h.extract()
        with pytest.raises(DBAPIError, match="is immutable"), h.engine.begin() as connection:
            connection.execute(text(statement))

    def test_revisions_reconstruct_every_version(self, h: Harness) -> None:
        draft_id = h.extract()
        h.patch(draft_id, {"merchant": "Acme Bistro Downtown"})
        h.patch(draft_id, {"business_purpose": "Team dinner"})

        snapshots = [r.snapshot_json for r in h.revisions(draft_id)]
        assert [s["merchant"] for s in snapshots] == [
            "Acme Bistro",
            "Acme Bistro Downtown",
            "Acme Bistro Downtown",
        ]
        assert [s["business_purpose"] for s in snapshots] == [None, None, "Team dinner"]


def _count(engine: Engine, model: type[Any]) -> int:
    with Session(engine) as session:
        return len(list(session.scalars(select(model))))


def test_one_recommendation_row_per_mapping_match(h: Harness) -> None:
    meals = h.category("MEALS")
    h.mapping("Acme Bistro", meals)
    h.extract()
    h.extract()
    assert _count(h.engine, CategoryRecommendation) == 2
    assert _count(h.engine, ExpenseDraft) == 2
