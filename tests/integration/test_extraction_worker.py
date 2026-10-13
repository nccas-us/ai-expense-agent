"""Extraction job runner against PostgreSQL with scripted providers (no network)."""

import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.ai.extractor import ReceiptExtractor
from app.ai.providers.base import ExtractionPrompt, ProviderOutput, ReceiptDocument
from app.domain.errors import AIProviderError, AIProviderUnavailable
from app.domain.processing.jobs import JobErrorCode, JobStatus, JobType
from app.domain.receipts.extraction import DEFAULT_EXTRACTION_VALIDATION
from app.integrations.storage.local import LocalFileStorage
from app.persistence.db import create_session_factory
from app.persistence.models import (
    AuditEvent,
    ExpenseDraft,
    ProcessingJob,
    Receipt,
    ReceiptExtraction,
)
from app.persistence.repositories.processing_jobs import ProcessingJobRepository
from app.services.extraction import (
    ExtractionJobPolicy,
    JobOutcome,
    ReceiptExtractionJobRunner,
)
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
from tests.fixtures.ai import ScriptedProvider, Step, valid_output

pytestmark = pytest.mark.postgres

LEASE_SECONDS = 600
RETRY_BASE_SECONDS = 30


class FakeClock:
    def __init__(self) -> None:
        # Just ahead of real time so jobs created by the API (available_at = now) are due.
        self.now = datetime.now(UTC) + timedelta(seconds=1)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


RunnerFactory = Callable[..., ReceiptExtractionJobRunner]


@pytest.fixture
def make_runner(db_engine: Engine, storage_root: Path, clock: FakeClock) -> RunnerFactory:
    def factory(provider: Any, *, max_attempts: int = 3) -> ReceiptExtractionJobRunner:
        return ReceiptExtractionJobRunner(
            session_factory=create_session_factory(db_engine),
            storage=LocalFileStorage(storage_root),
            extractor=ReceiptExtractor(provider),
            policy=ExtractionJobPolicy(
                max_attempts=max_attempts,
                retry_base_seconds=RETRY_BASE_SECONDS,
                lease_seconds=LEASE_SECONDS,
                validation=DEFAULT_EXTRACTION_VALIDATION,
            ),
            clock=clock,
        )

    return factory


def upload(client: TestClient, who: TestIdentity = EMPLOYEE_A, variant: str = "") -> uuid.UUID:
    response = client.post(
        "/api/v1/receipts",
        files={"file": ("receipt.pdf", receipt_files.pdf(variant), "application/pdf")},
        headers=who.headers,
    )
    assert response.status_code == 202, response.text
    return uuid.UUID(response.json()["receipt_id"])


def job_for(engine: Engine, receipt_id: uuid.UUID) -> ProcessingJob:
    with Session(engine) as session:
        job = session.scalar(select(ProcessingJob).where(ProcessingJob.entity_id == receipt_id))
        assert job is not None
        return job


def draft_for(engine: Engine, receipt_id: uuid.UUID) -> ExpenseDraft:
    with Session(engine) as session:
        draft = session.scalar(select(ExpenseDraft).where(ExpenseDraft.receipt_id == receipt_id))
        assert draft is not None
        return draft


def extractions(engine: Engine) -> list[ReceiptExtraction]:
    with Session(engine) as session:
        return list(session.scalars(select(ReceiptExtraction)))


def audit_actions(engine: Engine, receipt_id: uuid.UUID) -> list[AuditEvent]:
    with Session(engine) as session:
        return list(
            session.scalars(
                select(AuditEvent)
                .where(AuditEvent.entity_id == receipt_id)
                .order_by(AuditEvent.created_at)
            )
        )


def get_extraction(
    client: TestClient, receipt_id: uuid.UUID, who: TestIdentity = EMPLOYEE_A
) -> Any:
    return client.get(f"/api/v1/receipts/{receipt_id}/extraction", headers=who.headers)


class TestSuccessfulExtraction:
    def test_end_to_end_upload_extract_read(
        self, api_client: TestClient, db_engine: Engine, make_runner: RunnerFactory
    ) -> None:
        receipt_id = upload(api_client)
        provider = ScriptedProvider([valid_output()])

        result = make_runner(provider).run_next()

        assert result is not None
        assert result.outcome is JobOutcome.SUCCEEDED
        job = job_for(db_engine, receipt_id)
        assert (job.status, job.attempt_count, job.locked_at) == (JobStatus.SUCCEEDED, 1, None)
        # The provider received the stored artifact.
        assert provider.calls[0][0].content == receipt_files.pdf()

        response = get_extraction(api_client, receipt_id)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "COMPLETE"
        assert body["merchant"] == "Acme Bistro"
        assert body["transaction_date"] == "2026-10-10"
        assert body["total"] == {"amount": "48.27", "currency": "USD"}
        assert body["tip"] == {"amount": "8.00", "currency": "USD"}
        assert body["payment_hint"] == "Visa ending 1234"
        assert body["issues"] == []
        assert body["confidence"]["total"] == 0.99
        assert (body["provider"], body["model"]) == ("scripted", "scripted-model")
        assert body["prompt_version"] == "receipt-extraction-v1"
        assert body["validation_config_version"] == DEFAULT_EXTRACTION_VALIDATION.version
        # Not exposed: raw provider payload, token usage, provider request IDs.
        assert not {"raw_structured_output_json", "input_tokens", "model_request_id"} & set(body)

    def test_amounts_keep_the_scale_printed_on_the_receipt(
        self, api_client: TestClient, make_runner: RunnerFactory
    ) -> None:
        receipt_id = upload(api_client)
        output = valid_output(
            total={"amount": "1280", "currency": "JPY"},
            tax={"amount": "116", "currency": "JPY"},
            tip={"amount": "0.5000", "currency": "JPY"},
        )
        make_runner(ScriptedProvider([output])).run_next()

        body = get_extraction(api_client, receipt_id).json()
        assert body["total"] == {"amount": "1280", "currency": "JPY"}
        assert body["tip"] == {"amount": "0.5000", "currency": "JPY"}

    def test_success_is_audited_without_extracted_values(
        self, api_client: TestClient, db_engine: Engine, make_runner: RunnerFactory
    ) -> None:
        receipt_id = upload(api_client)
        make_runner(ScriptedProvider([valid_output()])).run_next()

        events = audit_actions(db_engine, receipt_id)
        assert [e.action for e in events] == ["RECEIPT_UPLOADED", "RECEIPT_EXTRACTED"]
        extracted = events[-1]
        assert (extracted.actor_type, extracted.actor_id) == ("AI", None)
        [row] = extractions(db_engine)
        assert extracted.event_metadata == {
            "extraction_id": str(row.id),
            "processing_job_id": str(job_for(db_engine, receipt_id).id),
            "attempt": 1,
            "provider": "scripted",
            "model": "scripted-model",
            "prompt_version": "receipt-extraction-v1",
            "validation_config_version": DEFAULT_EXTRACTION_VALIDATION.version,
            "status": "COMPLETE",
            "issue_codes": [],
            "expense_draft_id": str(draft_for(db_engine, receipt_id).id),
        }
        assert "Acme" not in str(extracted.event_metadata)

    def test_stored_evidence_is_redacted_and_provenanced(
        self, api_client: TestClient, db_engine: Engine, make_runner: RunnerFactory
    ) -> None:
        upload(api_client)
        output = valid_output(payment_hint="Visa 4111 1111 1111 1234")
        make_runner(ScriptedProvider([output])).run_next()

        [row] = extractions(db_engine)
        assert row.payment_hint_redacted == "Visa ****1234"
        assert row.raw_structured_output_json["payment_hint"] == "Visa ****1234"
        assert (row.input_tokens, row.output_tokens, row.latency_ms) == (1000, 200, 12)
        assert row.model_request_id == "req_test"

    def test_incomplete_extraction_is_stored_as_needs_review(
        self, api_client: TestClient, db_engine: Engine, make_runner: RunnerFactory
    ) -> None:
        receipt_id = upload(api_client)
        confidence = dict(valid_output()["confidence"], merchant=None, transaction_date=0.5)
        output = valid_output(merchant=None, confidence=confidence)

        result = make_runner(ScriptedProvider([output])).run_next()

        assert result is not None and result.outcome is JobOutcome.SUCCEEDED
        body = get_extraction(api_client, receipt_id).json()
        assert body["status"] == "NEEDS_REVIEW"
        assert body["issues"] == [
            {"code": "MISSING_REQUIRED_FIELD", "field": "merchant", "details": {}},
            {
                "code": "LOW_CONFIDENCE",
                "field": "transaction_date",
                "details": {"confidence": 0.5, "threshold": 0.85},
            },
        ]
        extracted = audit_actions(db_engine, receipt_id)[-1]
        assert extracted.event_metadata["issue_codes"] == [
            "LOW_CONFIDENCE",
            "MISSING_REQUIRED_FIELD",
        ]

    def test_nothing_due_returns_none(self, db_engine: Engine, make_runner: RunnerFactory) -> None:
        assert make_runner(ScriptedProvider([valid_output()])).run_next() is None

    def test_each_job_runs_once(
        self, api_client: TestClient, db_engine: Engine, make_runner: RunnerFactory
    ) -> None:
        upload(api_client, variant="1")
        upload(api_client, EMPLOYEE_B, variant="2")
        provider = ScriptedProvider([valid_output()])
        runner = make_runner(provider)

        outcomes = [runner.run_next(), runner.run_next(), runner.run_next()]

        assert [o.outcome if o else None for o in outcomes] == [
            JobOutcome.SUCCEEDED,
            JobOutcome.SUCCEEDED,
            None,
        ]
        assert len(provider.calls) == 2
        # Each extraction belongs to its receipt's organization.
        with Session(db_engine) as session:
            pairs = session.execute(
                select(ReceiptExtraction.organization_id, Receipt.organization_id).join(
                    Receipt, Receipt.id == ReceiptExtraction.receipt_id
                )
            ).all()
        assert len(pairs) == 2
        assert all(a == b for a, b in pairs)


class TestFailures:
    def test_transient_failure_retries_after_backoff(
        self,
        api_client: TestClient,
        db_engine: Engine,
        make_runner: RunnerFactory,
        clock: FakeClock,
    ) -> None:
        receipt_id = upload(api_client)
        provider = ScriptedProvider([AIProviderUnavailable("down"), valid_output()])
        runner = make_runner(provider)

        first = runner.run_next()

        assert first is not None
        assert (first.outcome, first.error_code) == (
            JobOutcome.RETRY_SCHEDULED,
            JobErrorCode.AI_PROVIDER_UNAVAILABLE,
        )
        job = job_for(db_engine, receipt_id)
        assert (job.status, job.attempt_count) == (JobStatus.RETRY_WAIT, 1)
        assert job.last_error_code == "AI_PROVIDER_UNAVAILABLE"
        assert job.available_at == clock.now + timedelta(seconds=RETRY_BASE_SECONDS)

        assert runner.run_next() is None  # not due yet
        clock.advance(RETRY_BASE_SECONDS)
        second = runner.run_next()

        assert second is not None and second.outcome is JobOutcome.SUCCEEDED
        job = job_for(db_engine, receipt_id)
        assert (job.status, job.attempt_count, job.last_error_code) == (
            JobStatus.SUCCEEDED,
            2,
            None,
        )

    @pytest.mark.parametrize(
        ("step", "code"),
        [
            (AIProviderUnavailable("down"), JobErrorCode.AI_PROVIDER_UNAVAILABLE),
            ("{not json", JobErrorCode.AI_OUTPUT_INVALID),
            (RuntimeError("bug"), JobErrorCode.INTERNAL_ERROR),
        ],
    )
    def test_retryable_failures_are_bounded_then_failed(
        self,
        api_client: TestClient,
        db_engine: Engine,
        make_runner: RunnerFactory,
        clock: FakeClock,
        step: Step,
        code: JobErrorCode,
    ) -> None:
        receipt_id = upload(api_client)
        runner = make_runner(ScriptedProvider([step]), max_attempts=3)

        outcomes = []
        for _ in range(3):
            result = runner.run_next()
            assert result is not None
            outcomes.append(result.outcome)
            clock.advance(3600)

        assert outcomes == [
            JobOutcome.RETRY_SCHEDULED,
            JobOutcome.RETRY_SCHEDULED,
            JobOutcome.FAILED,
        ]
        assert runner.run_next() is None
        job = job_for(db_engine, receipt_id)
        assert (job.status, job.attempt_count, job.last_error_code) == (
            JobStatus.FAILED,
            3,
            code.value,
        )
        assert extractions(db_engine) == []
        failed = audit_actions(db_engine, receipt_id)[-1]
        assert failed.action == "RECEIPT_EXTRACTION_FAILED"
        assert failed.actor_type == "SYSTEM"
        assert failed.event_metadata == {
            "processing_job_id": str(job.id),
            "attempts": 3,
            "error_code": code.value,
            "provider": "scripted",
            "model": "scripted-model",
        }

    def test_backoff_grows_exponentially(
        self,
        api_client: TestClient,
        db_engine: Engine,
        make_runner: RunnerFactory,
        clock: FakeClock,
    ) -> None:
        receipt_id = upload(api_client)
        runner = make_runner(ScriptedProvider([AIProviderUnavailable("down")]), max_attempts=4)
        delays = []
        for _ in range(3):
            attempt_time = clock.now
            runner.run_next()
            delays.append((job_for(db_engine, receipt_id).available_at - attempt_time).seconds)
            clock.advance(3600)
        assert delays == [30, 60, 120]

    def test_non_retryable_error_fails_on_first_attempt(
        self, api_client: TestClient, db_engine: Engine, make_runner: RunnerFactory
    ) -> None:
        receipt_id = upload(api_client)
        result = make_runner(ScriptedProvider([AIProviderError("bad key")])).run_next()

        assert result is not None
        assert (result.outcome, result.error_code) == (
            JobOutcome.FAILED,
            JobErrorCode.AI_PROVIDER_ERROR,
        )
        job = job_for(db_engine, receipt_id)
        assert (job.status, job.attempt_count) == (JobStatus.FAILED, 1)

    def test_missing_artifact_fails_without_calling_provider(
        self,
        api_client: TestClient,
        db_engine: Engine,
        make_runner: RunnerFactory,
        storage_root: Path,
    ) -> None:
        upload(api_client)
        for path in storage_root.rglob("*"):
            if path.is_file():
                path.unlink()
        provider = ScriptedProvider([valid_output()])

        result = make_runner(provider).run_next()

        assert result is not None
        assert result.error_code is JobErrorCode.RECEIPT_ARTIFACT_MISSING
        assert result.outcome is JobOutcome.FAILED
        assert provider.calls == []

    def test_tampered_artifact_is_never_extracted(
        self,
        api_client: TestClient,
        db_engine: Engine,
        make_runner: RunnerFactory,
        storage_root: Path,
    ) -> None:
        upload(api_client)
        [path] = [p for p in storage_root.rglob("*") if p.is_file()]
        path.write_bytes(receipt_files.pdf("tampered"))
        provider = ScriptedProvider([valid_output()])

        result = make_runner(provider).run_next()

        assert result is not None
        assert result.error_code is JobErrorCode.RECEIPT_INTEGRITY_MISMATCH
        assert result.outcome is JobOutcome.FAILED
        assert provider.calls == []


class _ConcurrentWorkerProvider:
    """While its own call is in flight, lets the lease expire and runs a second worker: the
    situation a hung or partitioned worker creates in production."""

    def __init__(self, clock: FakeClock, other_worker: Callable[[], Any]) -> None:
        self._clock = clock
        self._other_worker = other_worker
        self.other_result: Any = None

    name = "scripted"
    model = "scripted-model"

    def extract_receipt(
        self, document: ReceiptDocument, prompt: ExtractionPrompt
    ) -> ProviderOutput:
        self._clock.advance(LEASE_SECONDS + 1)
        self.other_result = self._other_worker()
        return ScriptedProvider([valid_output(merchant="Stale Worker")]).extract_receipt(
            document, prompt
        )


class TestLeases:
    def test_stale_worker_result_is_discarded_after_reclaim(
        self,
        api_client: TestClient,
        db_engine: Engine,
        make_runner: RunnerFactory,
        clock: FakeClock,
    ) -> None:
        receipt_id = upload(api_client)
        second_worker = make_runner(ScriptedProvider([valid_output(merchant="Second Worker")]))
        slow = _ConcurrentWorkerProvider(clock, second_worker.run_next)

        stale = make_runner(slow).run_next()

        assert stale is not None and stale.outcome is JobOutcome.LEASE_LOST
        assert slow.other_result.outcome is JobOutcome.SUCCEEDED
        [row] = extractions(db_engine)
        assert row.merchant == "Second Worker"
        job = job_for(db_engine, receipt_id)
        assert (job.status, job.attempt_count) == (JobStatus.SUCCEEDED, 2)

    def test_stale_worker_cannot_finish_while_reclaiming_worker_is_in_flight(
        self,
        api_client: TestClient,
        db_engine: Engine,
        make_runner: RunnerFactory,
        clock: FakeClock,
    ) -> None:
        """Status alone can't fence here (the job is RUNNING either way); attempt_count must."""
        receipt_id = upload(api_client)

        def reclaim_and_hold() -> None:
            with Session(db_engine) as session:
                job = ProcessingJobRepository(session).lock_next_runnable(
                    JobType.RECEIPT_EXTRACTION,
                    now=clock.now,
                    lease_expired_before=clock.now - timedelta(seconds=LEASE_SECONDS),
                )
                assert job is not None
                job.attempt_count += 1
                job.locked_at = clock.now
                session.commit()

        stale = make_runner(_ConcurrentWorkerProvider(clock, reclaim_and_hold)).run_next()

        assert stale is not None and stale.outcome is JobOutcome.LEASE_LOST
        assert extractions(db_engine) == []
        job = job_for(db_engine, receipt_id)
        assert (job.status, job.attempt_count) == (JobStatus.RUNNING, 2)

    def test_lease_expiry_on_final_attempt_fails_the_job(
        self,
        api_client: TestClient,
        db_engine: Engine,
        make_runner: RunnerFactory,
        clock: FakeClock,
    ) -> None:
        receipt_id = upload(api_client)
        reclaimer = make_runner(ScriptedProvider([valid_output()]), max_attempts=1)
        slow = _ConcurrentWorkerProvider(clock, reclaimer.run_next)

        stale = make_runner(slow, max_attempts=1).run_next()

        assert slow.other_result.outcome is JobOutcome.FAILED
        assert slow.other_result.error_code is JobErrorCode.LEASE_EXPIRED
        assert stale is not None and stale.outcome is JobOutcome.LEASE_LOST
        assert extractions(db_engine) == []
        job = job_for(db_engine, receipt_id)
        assert (job.status, job.last_error_code) == (JobStatus.FAILED, "LEASE_EXPIRED")
        assert audit_actions(db_engine, receipt_id)[-1].action == "RECEIPT_EXTRACTION_FAILED"

    def test_concurrent_workers_skip_locked_jobs(
        self,
        api_client: TestClient,
        db_engine: Engine,
        make_runner: RunnerFactory,
        clock: FakeClock,
    ) -> None:
        upload(api_client, variant="1")
        upload(api_client, variant="2")
        with Session(db_engine) as holder:
            # Another worker holds the row lock on the first due job (open transaction).
            held = ProcessingJobRepository(holder).lock_next_runnable(
                JobType.RECEIPT_EXTRACTION,
                now=clock.now,
                lease_expired_before=clock.now - timedelta(seconds=LEASE_SECONDS),
            )
            assert held is not None

            result = make_runner(ScriptedProvider([valid_output()])).run_next()

            assert result is not None and result.outcome is JobOutcome.SUCCEEDED
            assert result.job_id != held.id
            holder.rollback()


class TestExtractionReadAccess:
    @pytest.fixture
    def extracted_receipt(
        self, api_client: TestClient, make_runner: RunnerFactory
    ) -> Iterator[uuid.UUID]:
        receipt_id = upload(api_client)
        make_runner(ScriptedProvider([valid_output()])).run_next()
        yield receipt_id

    def test_owner_and_org_finance_can_read(
        self, api_client: TestClient, extracted_receipt: uuid.UUID
    ) -> None:
        for who in (EMPLOYEE_A, FINANCE_A, AUDITOR_A):
            assert get_extraction(api_client, extracted_receipt, who).status_code == 200

    def test_others_get_not_found(
        self, api_client: TestClient, extracted_receipt: uuid.UUID
    ) -> None:
        for who in (EMPLOYEE_A2, APPROVER_ONLY_A, EMPLOYEE_B, FINANCE_B):
            response = get_extraction(api_client, extracted_receipt, who)
            assert response.status_code == 404
            assert response.json()["error"]["code"] == "NOT_FOUND"

    def test_requires_authentication(
        self, api_client: TestClient, extracted_receipt: uuid.UUID
    ) -> None:
        response = api_client.get(f"/api/v1/receipts/{extracted_receipt}/extraction")
        assert response.status_code == 401

    def test_unknown_receipt_is_not_found(self, api_client: TestClient) -> None:
        response = get_extraction(api_client, uuid.uuid4())
        assert response.json()["error"]["code"] == "NOT_FOUND"

    def test_pending_extraction_reports_job_status(self, api_client: TestClient) -> None:
        receipt_id = upload(api_client)
        response = get_extraction(api_client, receipt_id)
        assert response.status_code == 404
        error = response.json()["error"]
        assert error["code"] == "EXTRACTION_NOT_AVAILABLE"
        assert error["details"] == {"processing_status": "PENDING"}


@pytest.mark.parametrize(
    "statement",
    ["UPDATE receipt_extractions SET merchant = 'edited'", "DELETE FROM receipt_extractions"],
)
def test_extractions_are_immutable_in_the_database(
    api_client: TestClient, db_engine: Engine, make_runner: RunnerFactory, statement: str
) -> None:
    upload(api_client)
    make_runner(ScriptedProvider([valid_output()])).run_next()
    with pytest.raises(DBAPIError, match="immutable"), db_engine.begin() as connection:
        connection.execute(text(statement))
    with Session(db_engine) as session:
        assert session.scalar(select(func.count()).select_from(ReceiptExtraction)) == 1
