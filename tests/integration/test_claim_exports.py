"""Export of approved claims end to end against PostgreSQL: queueing on approval, the job
runner (retries, failure, fencing), finance retries, idempotency and access. Mock and
scripted adapters only; no network."""

import hashlib
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.domain.expenses.exports import export_idempotency_key
from app.integrations.accounting.base import (
    ApprovedExpenseClaim,
    ExportRejected,
    ExportResult,
    ExportUnavailable,
)
from app.integrations.accounting.mock import MockExportAdapter
from app.main import create_app
from app.persistence.db import create_session_factory
from app.persistence.models import AuditEvent, ExportJob
from app.services.claim_exports import ExportJobPolicy, ExportJobRunner, ExportOutcome
from tests.conftest import (
    ADMIN_A,
    ADMIN_B,
    APPROVER_ONLY_A,
    AUDITOR_A,
    EMPLOYEE_A,
    FINANCE_A,
    TestIdentity,
)
from tests.fixtures.drafts import ClaimHarness, FakeClock

pytestmark = pytest.mark.postgres

Step = str | Exception | Callable[[ApprovedExpenseClaim], Any]


class ScriptedAdapter:
    """Plays back references or exceptions; a callable step runs mid-call. Records calls."""

    def __init__(self, steps: list[Step], name: str = "mock") -> None:
        self._steps = steps
        self._name = name
        self.calls: list[ApprovedExpenseClaim] = []

    @property
    def name(self) -> str:
        return self._name

    def export_claim(self, claim: ApprovedExpenseClaim) -> ExportResult:
        self.calls.append(claim)
        step = self._steps.pop(0) if len(self._steps) > 1 else self._steps[0]
        if callable(step) and not isinstance(step, Exception):
            step = step(claim)
        if isinstance(step, Exception):
            raise step
        return ExportResult(external_reference=str(step))


class ExportHarness(ClaimHarness):
    def approved(self, **kw: Any) -> dict[str, Any]:
        claim = self.submitted(**kw)
        [step] = claim["approvals"]
        response = self.act(step["approval_request_id"], "approve", APPROVER_ONLY_A)
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        return body

    def runner(self, adapter: Any, *, max_attempts: int = 3, lease: int = 300) -> ExportJobRunner:
        # Jobs are stamped with the real clock; start the fake one just after.
        self.clock.now = datetime.now(UTC) + timedelta(seconds=1)
        return ExportJobRunner(
            create_session_factory(self.engine),
            adapter,
            ExportJobPolicy(max_attempts=max_attempts, retry_base_seconds=60, lease_seconds=lease),
            clock=self.clock,
        )

    def export(self, claim_id: str, who: TestIdentity = FINANCE_A) -> Any:
        return self.client.post(f"/api/v1/claims/{claim_id}/export", headers=who.headers)

    def export_job(self) -> ExportJob:
        with Session(self.engine) as session:
            [job] = session.scalars(select(ExportJob)).all()
            return job

    def status(self, claim_id: str) -> str:
        status: str = self.claim(claim_id, FINANCE_A).json()["status"]
        return status


@pytest.fixture
def h(api_settings: Settings, db_engine: Engine, storage_root: Path) -> Iterator[ExportHarness]:
    settings = api_settings.model_copy(update={"export_adapter": "mock"})
    with TestClient(create_app(settings)) as client:
        harness = ExportHarness(client, db_engine, storage_root, FakeClock())
        harness.categories = harness.setup()
        assert harness.assign(EMPLOYEE_A, APPROVER_ONLY_A).status_code == 200
        yield harness


class TestQueueing:
    def test_approval_queues_the_export(self, h: ExportHarness) -> None:
        claim = h.approved()
        assert claim["status"] == "EXPORT_PENDING"
        assert claim["decided_at"] is not None
        export = claim["export"]
        assert (export["adapter_type"], export["status"], export["external_reference"]) == (
            "mock",
            "PENDING",
            None,
        )
        job = h.export_job()
        assert job.idempotency_key == f"expense-claim:{claim['claim_id']}"
        actions = {e.action for e in h.claim_events(claim["claim_id"])}
        assert {"EXPENSE_CLAIM_APPROVED", "EXPENSE_CLAIM_EXPORT_REQUESTED"} <= actions

    def test_the_mock_adapter_exports(self, h: ExportHarness) -> None:
        claim = h.approved()
        result = h.runner(MockExportAdapter()).run_next()

        assert result is not None and result.outcome is ExportOutcome.SUCCEEDED
        body = h.claim(claim["claim_id"], EMPLOYEE_A).json()
        assert body["status"] == "EXPORTED"
        reference = body["export"]["external_reference"]
        assert reference.startswith("MOCK-")
        # Derived from the idempotency key, as a deduplicating target would return it.
        key = f"expense-claim:{claim['claim_id']}"
        assert reference == "MOCK-" + hashlib.sha256(key.encode()).hexdigest()[:16].upper()
        with Session(h.engine) as session:
            event = session.scalar(
                select(AuditEvent).where(AuditEvent.action == "EXPENSE_CLAIM_EXPORTED")
            )
        assert event is not None
        assert (event.actor_type, event.actor_id) == ("SYSTEM", None)
        assert event.event_metadata["external_reference"] == reference
        assert h.runner(MockExportAdapter()).run_next() is None

    def test_the_adapter_gets_a_canonical_claim(self, h: ExportHarness, db_engine: Engine) -> None:
        with db_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE expense_categories SET external_mapping_json = "
                    "'{\"gl_account\": \"6420\"}' WHERE code = 'MEALS'"
                )
            )
        claim = h.approved()
        adapter = ScriptedAdapter(["ERP-1"])
        h.runner(adapter).run_next()

        [sent] = adapter.calls
        assert sent.idempotency_key == export_idempotency_key(uuid.UUID(claim["claim_id"]))
        assert (sent.title, str(sent.total.amount), sent.total.currency) == (
            "Client visit",
            "48.27",
            "USD",
        )
        assert sent.employee_user_id == EMPLOYEE_A.identity.user_id
        [expense] = sent.lines
        assert (expense.merchant, str(expense.amount.amount), expense.amount.currency) == (
            "Acme Bistro",
            "48.27",
            "USD",
        )
        assert (expense.category_code, expense.category_name) == ("MEALS", "Meals")
        assert dict(expense.category_external_mapping) == {"gl_account": "6420"}
        assert expense.business_purpose == "Client lunch"
        assert len(expense.receipt_sha256) == 64
        # How the employee is paid is not the accounting system's business.
        assert not any("zelle" in field or "check" in field for field in vars(sent))

    def test_without_an_adapter_nothing_is_queued(
        self, api_client: TestClient, db_engine: Engine, storage_root: Path
    ) -> None:
        plain = ExportHarness(api_client, db_engine, storage_root, FakeClock())
        plain.categories = plain.setup()
        plain.assign(EMPLOYEE_A, APPROVER_ONLY_A)
        claim = plain.approved()
        assert (claim["status"], claim["export"]) == ("APPROVED", None)
        response = plain.export(claim["claim_id"])
        assert (response.status_code, response.json()["error"]["code"]) == (
            409,
            "EXPORT_NOT_CONFIGURED",
        )


class TestRetries:
    def test_transient_failure_retries_with_the_same_key(self, h: ExportHarness) -> None:
        claim = h.approved()
        adapter = ScriptedAdapter([ExportUnavailable("ERP_TIMEOUT"), "ERP-42"])
        runner = h.runner(adapter)

        first = runner.run_next()
        assert first is not None and first.outcome is ExportOutcome.RETRY_SCHEDULED
        job = h.export_job()
        assert (job.status, job.last_error_code, job.attempt_count) == (
            "RETRY_WAIT",
            "ERP_TIMEOUT",
            1,
        )
        assert runner.run_next() is None  # backing off
        assert h.status(claim["claim_id"]) == "EXPORT_PENDING"

        h.clock.now += timedelta(seconds=61)
        second = runner.run_next()
        assert second is not None and second.outcome is ExportOutcome.SUCCEEDED
        assert [c.idempotency_key for c in adapter.calls] == [
            f"expense-claim:{claim['claim_id']}"
        ] * 2
        assert h.claim(claim["claim_id"], FINANCE_A).json()["export"]["external_reference"] == (
            "ERP-42"
        )

    def test_exhausted_retries_fail_and_tell_finance(self, h: ExportHarness) -> None:
        claim = h.approved()
        runner = h.runner(ScriptedAdapter([ExportUnavailable()]), max_attempts=2)
        runner.run_next()
        h.clock.now += timedelta(seconds=61)
        result = runner.run_next()

        assert result is not None and result.outcome is ExportOutcome.FAILED
        body = h.claim(claim["claim_id"], FINANCE_A).json()
        assert (body["status"], body["export"]["status"], body["export"]["last_error_code"]) == (
            "EXPORT_FAILED",
            "FAILED",
            "EXPORT_UNAVAILABLE",
        )
        note = h.outbox()[-1]
        assert (note.event_type, note.recipient_role) == ("EXPORT_FAILED", "FINANCE")

    def test_rejection_fails_at_once(self, h: ExportHarness) -> None:
        claim = h.approved()
        result = h.runner(ScriptedAdapter([ExportRejected("PERIOD_CLOSED")])).run_next()
        assert result is not None and result.outcome is ExportOutcome.FAILED
        assert (h.export_job().attempt_count, h.export_job().last_error_code) == (
            1,
            "PERIOD_CLOSED",
        )
        assert h.status(claim["claim_id"]) == "EXPORT_FAILED"

    def test_unexpected_adapter_errors_are_retried(self, h: ExportHarness) -> None:
        h.approved()
        result = h.runner(ScriptedAdapter([RuntimeError("bug")])).run_next()
        assert result is not None and result.outcome is ExportOutcome.RETRY_SCHEDULED
        assert h.export_job().last_error_code == "INTERNAL_ERROR"

    def test_finance_retries_a_failed_export(self, h: ExportHarness) -> None:
        claim = h.approved()
        h.runner(ScriptedAdapter([ExportRejected()])).run_next()

        response = h.export(claim["claim_id"])

        assert response.status_code == 202, response.text
        body = response.json()
        assert (body["status"], body["attempt_count"], body["last_error_code"]) == (
            "PENDING",
            0,
            None,
        )
        assert body["export_job_id"] == str(h.export_job().id)  # same job, same key
        assert h.status(claim["claim_id"]) == "EXPORT_PENDING"
        assert h.runner(ScriptedAdapter(["ERP-7"])).run_next() is not None
        assert h.status(claim["claim_id"]) == "EXPORTED"


class TestFencing:
    def test_a_reclaimed_job_finishes_once(self, h: ExportHarness) -> None:
        claim = h.approved()
        second = ScriptedAdapter(["ERP-B"])
        outcomes: list[Any] = []

        def stall_then_let_another_worker_take_over(_: ApprovedExpenseClaim) -> str:
            # Our lease expires while we wait on the target; another worker reclaims the job
            # and finishes it with the same idempotency key.
            h.clock.now += timedelta(seconds=301)
            outcomes.append(
                ExportJobRunner(
                    create_session_factory(h.engine),
                    second,
                    ExportJobPolicy(3, 60, 300),
                    clock=h.clock,
                ).run_next()
            )
            return "ERP-A"

        first = h.runner(ScriptedAdapter([stall_then_let_another_worker_take_over])).run_next()

        assert first is not None and first.outcome is ExportOutcome.LEASE_LOST
        assert outcomes[0].outcome is ExportOutcome.SUCCEEDED
        assert h.claim(claim["claim_id"], FINANCE_A).json()["export"]["external_reference"] == (
            "ERP-B"
        )
        assert second.calls[0].idempotency_key == f"expense-claim:{claim['claim_id']}"
        with Session(h.engine) as session:
            exported = session.scalars(
                select(AuditEvent).where(AuditEvent.action == "EXPENSE_CLAIM_EXPORTED")
            ).all()
        assert len(exported) == 1

    def test_expired_last_attempt_fails_instead_of_running_again(self, h: ExportHarness) -> None:
        claim = h.approved()

        def die(_: ApprovedExpenseClaim) -> str:
            raise KeyboardInterrupt  # stands in for a worker that dies mid-call

        with pytest.raises(KeyboardInterrupt):
            h.runner(ScriptedAdapter([die]), max_attempts=1).run_next()
        h.clock.now += timedelta(seconds=301)
        result = ExportJobRunner(
            create_session_factory(h.engine),
            ScriptedAdapter(["never"]),
            ExportJobPolicy(1, 60, 300),
            clock=h.clock,
        ).run_next()
        assert result is not None and result.outcome is ExportOutcome.FAILED
        assert (h.export_job().last_error_code, h.status(claim["claim_id"])) == (
            "LEASE_EXPIRED",
            "EXPORT_FAILED",
        )


class TestRequestApi:
    def test_requests_are_idempotent(self, h: ExportHarness) -> None:
        claim = h.approved()
        pending = h.export(claim["claim_id"])
        assert pending.status_code == 200
        assert pending.json()["status"] == "PENDING"
        h.runner(MockExportAdapter()).run_next()
        done = h.export(claim["claim_id"])
        assert (done.status_code, done.json()["status"]) == (200, "SUCCEEDED")
        with Session(h.engine) as session:
            assert len(session.scalars(select(ExportJob)).all()) == 1

    @pytest.mark.parametrize(
        ("who", "expected"), [(EMPLOYEE_A, 403), (AUDITOR_A, 403), (ADMIN_B, 404)]
    )
    def test_only_finance_and_admin_export(
        self, h: ExportHarness, who: TestIdentity, expected: int
    ) -> None:
        claim = h.approved()
        h.runner(ScriptedAdapter([ExportRejected()])).run_next()
        assert h.export(claim["claim_id"], who).status_code == expected
        assert h.export(claim["claim_id"], ADMIN_A).status_code == 202

    def test_unapproved_claims_cannot_be_exported(self, h: ExportHarness) -> None:
        claim = h.submitted()
        response = h.export(claim["claim_id"])
        assert (response.status_code, response.json()["error"]["code"]) == (
            409,
            "INVALID_STATE_TRANSITION",
        )

    def test_export_job_reads(self, h: ExportHarness) -> None:
        claim = h.approved()
        job_id = h.claim(claim["claim_id"], FINANCE_A).json()["export"]["export_job_id"]
        url = f"/api/v1/export-jobs/{job_id}"
        for who in (FINANCE_A, ADMIN_A, AUDITOR_A):
            assert h.client.get(url, headers=who.headers).json()["claim_id"] == claim["claim_id"]
        for who in (EMPLOYEE_A, APPROVER_ONLY_A, ADMIN_B):
            assert h.client.get(url, headers=who.headers).status_code == 404

    def test_one_job_per_claim_and_target(self, h: ExportHarness, db_engine: Engine) -> None:
        h.approved()
        with pytest.raises(IntegrityError), db_engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO export_jobs (id, organization_id, claim_id, adapter_type, "
                    "idempotency_key, status, attempt_count, available_at, created_at, "
                    "updated_at) SELECT :id, organization_id, claim_id, adapter_type, "
                    "idempotency_key, 'PENDING', 0, now(), now(), now() FROM export_jobs"
                ),
                {"id": uuid.uuid4()},
            )
