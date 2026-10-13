"""Runs RECEIPT_EXTRACTION jobs (ADR-010).

One attempt = three short transactions with the slow provider call outside any of them:
  1. claim:   lock a due job (SKIP LOCKED), mark RUNNING, attempt_count += 1, commit.
  2. extract: load and verify the artifact, call the provider, validate the output.
  3. finish:  re-lock the job only if it is still on our attempt (fencing), then write the
              extraction, its expense draft (Phase 3) and audit events and mark SUCCEEDED, or
              schedule a retry / mark FAILED.

A worker that dies mid-attempt leaves the job RUNNING; once its lease expires another worker
reclaims it. Failed attempts never write partial expense state (NFR-003).
"""

import hashlib
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.ai.extractor import ExtractionResult, ReceiptExtractor
from app.ai.providers.base import ReceiptDocument
from app.domain.audit.events import ActorType, AuditAction, EntityType
from app.domain.errors import (
    AIOutputInvalid,
    AIProviderError,
    AIProviderUnavailable,
    ReceiptNotProcessable,
)
from app.domain.money import Money
from app.domain.processing.jobs import JobErrorCode, JobStatus, JobType
from app.domain.receipts.extraction import (
    ExtractionAssessment,
    ExtractionValidationConfig,
    LineItem,
    assess_extraction,
)
from app.domain.receipts.file_types import ReceiptFileType
from app.integrations.storage.base import ObjectNotFound, ObjectStorage, ObjectStorageError
from app.persistence.db import utcnow
from app.persistence.models import AuditEvent, ProcessingJob, ReceiptExtraction
from app.persistence.repositories.audit_events import AuditEventRepository
from app.persistence.repositories.processing_jobs import ProcessingJobRepository
from app.persistence.repositories.receipt_extractions import ReceiptExtractionRepository
from app.persistence.repositories.receipts import ReceiptRepository
from app.services.expense_drafts import DraftEngine

logger = logging.getLogger(__name__)

_MAX_BACKOFF_SECONDS = 3600


@dataclass(frozen=True)
class ExtractionJobPolicy:
    max_attempts: int
    retry_base_seconds: int
    lease_seconds: int
    validation: ExtractionValidationConfig

    def backoff(self, attempt: int) -> timedelta:
        return timedelta(
            seconds=min(self.retry_base_seconds * 2 ** (attempt - 1), _MAX_BACKOFF_SECONDS)
        )


class JobOutcome(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    RETRY_SCHEDULED = "RETRY_SCHEDULED"
    FAILED = "FAILED"
    # Our lease expired and another worker took over; this attempt's result was discarded.
    LEASE_LOST = "LEASE_LOST"


@dataclass(frozen=True)
class JobRunResult:
    job_id: uuid.UUID
    outcome: JobOutcome
    error_code: JobErrorCode | None = None


@dataclass(frozen=True)
class _ClaimedJob:
    job_id: uuid.UUID
    organization_id: uuid.UUID
    receipt_id: uuid.UUID
    attempt: int


class _AttemptFailed(Exception):
    def __init__(self, code: JobErrorCode, *, retryable: bool) -> None:
        super().__init__(code.value)
        self.code = code
        self.retryable = retryable


class ReceiptExtractionJobRunner:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        storage: ObjectStorage,
        extractor: ReceiptExtractor,
        policy: ExtractionJobPolicy,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._session_factory = session_factory
        self._storage = storage
        self._extractor = extractor
        self._policy = policy
        self._clock = clock

    def run_next(self) -> JobRunResult | None:
        """Process one due job. Returns None when nothing is due."""
        claimed = self._claim()
        if claimed is None or isinstance(claimed, JobRunResult):
            return claimed
        try:
            result = self._extract(claimed)
        except _AttemptFailed as failure:
            return self._fail_attempt(claimed, failure.code, retryable=failure.retryable)
        except Exception:
            # A bug, not an expected failure. Record it on the job (bounded retries, then
            # FAILED) instead of leaving it RUNNING until the lease expires, and keep the worker
            # alive. Logged with the traceback for diagnosis; job IDs only, no contents.
            logger.exception("Unexpected error in extraction job %s", claimed.job_id)
            return self._fail_attempt(claimed, JobErrorCode.INTERNAL_ERROR, retryable=True)
        return self._succeed(claimed, result)

    def _claim(self) -> _ClaimedJob | JobRunResult | None:
        now = self._clock()
        with self._session_factory() as session:
            jobs = ProcessingJobRepository(session)
            job = jobs.lock_next_runnable(
                JobType.RECEIPT_EXTRACTION,
                now=now,
                lease_expired_before=now - timedelta(seconds=self._policy.lease_seconds),
            )
            if job is None:
                return None
            if job.attempt_count >= self._policy.max_attempts:
                # Only reachable for a reclaimed RUNNING job: its final attempt's worker died
                # or hung. Stop here rather than exceed the attempt budget.
                self._mark_failed(session, job, JobErrorCode.LEASE_EXPIRED)
                session.commit()
                return JobRunResult(job.id, JobOutcome.FAILED, JobErrorCode.LEASE_EXPIRED)
            job.status = JobStatus.RUNNING.value
            job.attempt_count += 1
            job.locked_at = now
            claimed = _ClaimedJob(job.id, job.organization_id, job.entity_id, job.attempt_count)
            session.commit()
        logger.info("Claimed extraction job %s (attempt %d)", claimed.job_id, claimed.attempt)
        return claimed

    def _extract(self, claimed: _ClaimedJob) -> ExtractionResult:
        document = self._load_document(claimed)
        try:
            return self._extractor.extract(document)
        except (AIProviderUnavailable, AIOutputInvalid) as exc:
            raise _AttemptFailed(JobErrorCode(exc.code), retryable=True) from exc
        except (AIProviderError, ReceiptNotProcessable) as exc:
            raise _AttemptFailed(JobErrorCode(exc.code), retryable=False) from exc

    def _load_document(self, claimed: _ClaimedJob) -> ReceiptDocument:
        with self._session_factory() as session:
            receipt = ReceiptRepository(session).get(claimed.organization_id, claimed.receipt_id)
            if receipt is None:
                raise _AttemptFailed(JobErrorCode.RECEIPT_ARTIFACT_MISSING, retryable=False)
            object_key, expected_sha256 = receipt.object_key, receipt.sha256
            media_type = ReceiptFileType(receipt.content_type)
        try:
            content = self._storage.get(object_key)
        except ObjectNotFound as exc:
            raise _AttemptFailed(JobErrorCode.RECEIPT_ARTIFACT_MISSING, retryable=False) from exc
        except (ObjectStorageError, OSError) as exc:
            raise _AttemptFailed(JobErrorCode.STORAGE_UNAVAILABLE, retryable=True) from exc
        # The stored hash is the evidence of what was uploaded; never extract from other bytes.
        if hashlib.sha256(content).hexdigest() != expected_sha256:
            raise _AttemptFailed(JobErrorCode.RECEIPT_INTEGRITY_MISMATCH, retryable=False)
        return ReceiptDocument(content=content, media_type=media_type)

    def _succeed(self, claimed: _ClaimedJob, result: ExtractionResult) -> JobRunResult:
        now = self._clock()
        assessment = assess_extraction(result.receipt, self._policy.validation, now.date())
        with self._session_factory() as session:
            job = ProcessingJobRepository(session).lock_running_attempt(
                claimed.job_id, claimed.attempt
            )
            if job is None:
                return self._lease_lost(claimed)
            receipt = ReceiptRepository(session).get(claimed.organization_id, claimed.receipt_id)
            if receipt is None:
                raise RuntimeError(f"Receipt {claimed.receipt_id} vanished during extraction.")
            extraction = _extraction_row(claimed, result, assessment, self._policy.validation)
            ReceiptExtractionRepository(session).add(extraction)
            session.flush()
            # Same transaction: an extraction never exists without its draft (Phase 3).
            draft = DraftEngine(session).create_from_extraction(
                extraction, receipt.owner_user_id, now
            )
            job.status = JobStatus.SUCCEEDED.value
            job.locked_at = None
            job.last_error_code = None
            AuditEventRepository(session).append(
                AuditEvent(
                    id=uuid.uuid4(),
                    organization_id=claimed.organization_id,
                    actor_type=ActorType.AI.value,
                    actor_id=None,
                    action=AuditAction.RECEIPT_EXTRACTED.value,
                    entity_type=EntityType.RECEIPT.value,
                    entity_id=claimed.receipt_id,
                    request_id=None,
                    # Provenance and outcome only; extracted values stay in receipt_extractions.
                    event_metadata={
                        "extraction_id": str(extraction.id),
                        "processing_job_id": str(claimed.job_id),
                        "attempt": claimed.attempt,
                        "provider": result.metadata.provider,
                        "model": result.metadata.model,
                        "prompt_version": result.prompt_version,
                        "validation_config_version": self._policy.validation.version,
                        "status": assessment.status.value,
                        "issue_codes": sorted({issue.code.value for issue in assessment.issues}),
                        "expense_draft_id": str(draft.id) if draft else None,
                    },
                )
            )
            session.commit()
        logger.info("Extraction job %s succeeded: %s", claimed.job_id, assessment.status.value)
        return JobRunResult(claimed.job_id, JobOutcome.SUCCEEDED)

    def _fail_attempt(
        self, claimed: _ClaimedJob, code: JobErrorCode, *, retryable: bool
    ) -> JobRunResult:
        now = self._clock()
        with self._session_factory() as session:
            job = ProcessingJobRepository(session).lock_running_attempt(
                claimed.job_id, claimed.attempt
            )
            if job is None:
                return self._lease_lost(claimed)
            if retryable and claimed.attempt < self._policy.max_attempts:
                job.status = JobStatus.RETRY_WAIT.value
                job.available_at = now + self._policy.backoff(claimed.attempt)
                job.locked_at = None
                job.last_error_code = code.value
                outcome = JobOutcome.RETRY_SCHEDULED
            else:
                self._mark_failed(session, job, code)
                outcome = JobOutcome.FAILED
            session.commit()
        logger.warning(
            "Extraction job %s attempt %d failed: %s -> %s",
            claimed.job_id,
            claimed.attempt,
            code.value,
            outcome.value,
        )
        return JobRunResult(claimed.job_id, outcome, code)

    def _mark_failed(self, session: Session, job: ProcessingJob, code: JobErrorCode) -> None:
        job.status = JobStatus.FAILED.value
        job.locked_at = None
        job.last_error_code = code.value
        provider = self._extractor.provider
        AuditEventRepository(session).append(
            AuditEvent(
                id=uuid.uuid4(),
                organization_id=job.organization_id,
                actor_type=ActorType.SYSTEM.value,
                actor_id=None,
                action=AuditAction.RECEIPT_EXTRACTION_FAILED.value,
                entity_type=EntityType.RECEIPT.value,
                entity_id=job.entity_id,
                request_id=None,
                event_metadata={
                    "processing_job_id": str(job.id),
                    "attempts": job.attempt_count,
                    "error_code": code.value,
                    "provider": provider.name,
                    "model": provider.model,
                },
            )
        )

    def _lease_lost(self, claimed: _ClaimedJob) -> JobRunResult:
        logger.warning(
            "Extraction job %s attempt %d lost its lease; result discarded",
            claimed.job_id,
            claimed.attempt,
        )
        return JobRunResult(claimed.job_id, JobOutcome.LEASE_LOST)


def _money_json(money: Money | None) -> dict[str, str] | None:
    if money is None:
        return None
    return {"amount": str(money.amount), "currency": money.currency}


def _line_item_json(item: LineItem) -> dict[str, Any]:
    return {
        "description": item.description,
        "quantity": str(item.quantity) if item.quantity is not None else None,
        "amount": _money_json(item.amount),
    }


def _extraction_row(
    claimed: _ClaimedJob,
    result: ExtractionResult,
    assessment: ExtractionAssessment,
    validation: ExtractionValidationConfig,
) -> ReceiptExtraction:
    receipt = result.receipt
    return ReceiptExtraction(
        id=uuid.uuid4(),
        organization_id=claimed.organization_id,
        receipt_id=claimed.receipt_id,
        processing_job_id=claimed.job_id,
        provider=result.metadata.provider,
        model=result.metadata.model,
        prompt_version=result.prompt_version,
        validation_config_version=validation.version,
        status=assessment.status.value,
        merchant=receipt.merchant,
        transaction_date=receipt.transaction_date,
        total_amount=receipt.total.amount if receipt.total else None,
        currency=receipt.total.currency if receipt.total else None,
        tax_amount=receipt.tax.amount if receipt.tax else None,
        tax_currency=receipt.tax.currency if receipt.tax else None,
        tip_amount=receipt.tip.amount if receipt.tip else None,
        tip_currency=receipt.tip.currency if receipt.tip else None,
        receipt_number=receipt.receipt_number,
        payment_hint_redacted=receipt.payment_hint,
        line_items_json=[_line_item_json(item) for item in receipt.line_items],
        confidence_json={name.value: value for name, value in receipt.confidence.items()},
        issues_json=[
            {
                "code": issue.code.value,
                "field": issue.field.value if issue.field else None,
                "details": dict(issue.details),
            }
            for issue in assessment.issues
        ],
        raw_structured_output_json=result.sanitized_output,
        model_request_id=result.metadata.request_id,
        latency_ms=result.metadata.latency_ms,
        input_tokens=result.metadata.input_tokens,
        output_tokens=result.metadata.output_tokens,
    )
