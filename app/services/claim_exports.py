"""Export of approved claims to the accounting system (Phase 6, ADR-016).

Approval queues the export automatically when an adapter is configured; finance can also
request or retry one. The worker runs export jobs like extraction jobs: claim with
`FOR UPDATE SKIP LOCKED` and a lease, call the adapter outside any transaction, and finish
only if the lease token is still ours. Every attempt sends the same idempotency key, so a
retry after a lost response or an expired lease can't create a second entry in the target.

Lock order: claim, then export job (after draft, assignment and approval request; see
expense_claims.py).
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.domain.approvals.notifications import NotificationEvent
from app.domain.audit.events import ActorType, AuditAction, EntityType
from app.domain.errors import AuthorizationError, ExportNotConfigured, NotFound
from app.domain.expenses.claims import ClaimStatus
from app.domain.expenses.exports import ExportErrorCode, ExportJobStatus, export_idempotency_key
from app.domain.money import Money
from app.integrations.accounting.base import (
    ApprovedExpenseClaim,
    ApprovedExpenseLine,
    ExpenseExportAdapter,
    ExportRejected,
    ExportUnavailable,
)
from app.persistence.db import utcnow
from app.persistence.models import AuditEvent, ExpenseClaim, ExportJob
from app.persistence.repositories.audit_events import AuditEventRepository
from app.persistence.repositories.expense_categories import ExpenseCategoryRepository
from app.persistence.repositories.expense_claims import ExpenseClaimRepository
from app.persistence.repositories.export_jobs import ExportJobRepository
from app.persistence.repositories.receipts import ReceiptRepository
from app.security.authorization import can_request_export, can_view_exports
from app.security.principal import Principal, Role
from app.services.expense_claims import ClaimWorkflow, transition, visible_claim

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ExportJobView:
    export_job_id: uuid.UUID
    claim_id: uuid.UUID
    adapter_type: str
    status: ExportJobStatus
    attempt_count: int
    external_reference: str | None
    last_error_code: str | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


def export_job_view(job: ExportJob) -> ExportJobView:
    return ExportJobView(
        export_job_id=job.id,
        claim_id=job.claim_id,
        adapter_type=job.adapter_type,
        status=ExportJobStatus(job.status),
        attempt_count=job.attempt_count,
        external_reference=job.external_reference,
        last_error_code=job.last_error_code,
        completed_at=job.completed_at,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


def _audit(
    session: Session,
    claim: ExpenseClaim,
    action: AuditAction,
    actor_type: ActorType,
    actor_id: uuid.UUID | None,
    request_id: str | None,
    metadata: dict[str, Any],
) -> None:
    AuditEventRepository(session).append(
        AuditEvent(
            id=uuid.uuid4(),
            organization_id=claim.organization_id,
            actor_type=actor_type.value,
            actor_id=actor_id,
            action=action.value,
            entity_type=EntityType.EXPENSE_CLAIM.value,
            entity_id=claim.id,
            request_id=request_id,
            event_metadata=metadata,
        )
    )


def queue_export(
    session: Session,
    claim: ExpenseClaim,
    adapter_type: str,
    *,
    actor_type: ActorType,
    actor_id: uuid.UUID | None,
    request_id: str | None,
    now: datetime,
) -> ExportJob:
    """Move an APPROVED or EXPORT_FAILED claim (locked by the caller) to EXPORT_PENDING and
    create or re-arm its export job. Never commits."""
    transition(claim, ClaimStatus.EXPORT_PENDING)
    jobs = ExportJobRepository(session)
    key = export_idempotency_key(claim.id)
    job = jobs.get_by_key(claim.organization_id, adapter_type, key, for_update=True)
    retry = job is not None
    if job is None:
        job = ExportJob(
            id=uuid.uuid4(),
            organization_id=claim.organization_id,
            claim_id=claim.id,
            adapter_type=adapter_type,
            idempotency_key=key,
            attempt_count=0,
        )
        jobs.add(job)
    # A FAILED job holds no lease, so a fresh attempt budget is safe; the same key keeps the
    # target from creating a second entry if an earlier attempt did reach it.
    job.status = ExportJobStatus.PENDING.value
    job.attempt_count = 0
    job.available_at = now
    job.locked_at = None
    job.lease_token = None
    job.last_error_code = None
    session.flush()
    _audit(
        session,
        claim,
        AuditAction.EXPENSE_CLAIM_EXPORT_REQUESTED,
        actor_type,
        actor_id,
        request_id,
        {"export_job_id": str(job.id), "adapter_type": adapter_type, "retry": retry},
    )
    return job


class ClaimExportService:
    def __init__(self, session: Session, adapter_type: str | None) -> None:
        self._session = session
        self._adapter_type = adapter_type
        self._claims = ExpenseClaimRepository(session)
        self._jobs = ExportJobRepository(session)

    def request(
        self,
        principal: Principal,
        claim_id: uuid.UUID,
        *,
        request_id: str | None,
        now: datetime | None = None,
    ) -> tuple[ExportJobView, bool]:
        """Returns (job, changed). Idempotent: a pending or finished export is returned as is."""
        visible = visible_claim(self._claims, principal, claim_id)
        if not can_request_export(principal):
            raise AuthorizationError("Only finance or admin can export claims.")
        if self._adapter_type is None:
            raise ExportNotConfigured("No accounting export is configured.")
        claim = self._claims.get(principal.organization_id, visible.id, for_update=True)
        if claim is None:
            raise NotFound("Expense claim not found.")
        status = ClaimStatus(claim.status)
        if status in (ClaimStatus.EXPORT_PENDING, ClaimStatus.EXPORTED):
            job = self._jobs.latest_for_claim(claim.organization_id, claim.id)
            if job is not None:
                return export_job_view(job), False
        job = queue_export(
            self._session,
            claim,
            self._adapter_type,
            actor_type=ActorType.USER,
            actor_id=principal.user_id,
            request_id=request_id,
            now=now or utcnow(),
        )
        self._session.commit()
        return export_job_view(job), True

    def get_job(self, principal: Principal, job_id: uuid.UUID) -> ExportJobView:
        job = self._jobs.get(principal.organization_id, job_id)
        if job is None or not can_view_exports(principal):
            raise NotFound("Export job not found.")
        return export_job_view(job)


@dataclass(frozen=True)
class ExportJobPolicy:
    max_attempts: int
    retry_base_seconds: int
    lease_seconds: int


class ExportOutcome(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    RETRY_SCHEDULED = "RETRY_SCHEDULED"
    FAILED = "FAILED"
    LEASE_LOST = "LEASE_LOST"


@dataclass(frozen=True)
class ExportRunResult:
    export_job_id: uuid.UUID
    outcome: ExportOutcome
    error_code: str | None = None


@dataclass(frozen=True)
class _Claimed:
    job_id: uuid.UUID
    lease_token: uuid.UUID
    payload: ApprovedExpenseClaim


class _AttemptFailed(Exception):
    def __init__(self, code: str, *, retryable: bool) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable


class ExportJobRunner:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        adapter: ExpenseExportAdapter,
        policy: ExportJobPolicy,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._session_factory = session_factory
        self._adapter = adapter
        self._policy = policy
        self._clock = clock

    def run_next(self) -> ExportRunResult | None:
        """Process one due export job for this adapter. Returns None when nothing is due."""
        claimed = self._claim()
        if claimed is None or isinstance(claimed, ExportRunResult):
            return claimed
        try:
            try:
                result = self._adapter.export_claim(claimed.payload)
            except ExportUnavailable as exc:
                raise _AttemptFailed(exc.code, retryable=True) from exc
            except ExportRejected as exc:
                raise _AttemptFailed(exc.code, retryable=False) from exc
        except _AttemptFailed as failure:
            return self._fail_attempt(claimed, failure.code[:64], retryable=failure.retryable)
        except Exception:
            # A bug in an adapter: record it (bounded retries) instead of leaving the job
            # RUNNING until its lease expires. IDs only in the log.
            logger.exception("Unexpected error in export job %s", claimed.job_id)
            return self._fail_attempt(claimed, ExportErrorCode.INTERNAL_ERROR.value, retryable=True)
        return self._succeed(claimed, result.external_reference[:128])

    def _claim(self) -> _Claimed | ExportRunResult | None:
        now = self._clock()
        with self._session_factory() as session:
            jobs = ExportJobRepository(session)
            job = jobs.lock_next_runnable(
                self._adapter.name,
                now=now,
                lease_expired_before=now - timedelta(seconds=self._policy.lease_seconds),
            )
            if job is None:
                return None
            if job.attempt_count >= self._policy.max_attempts:
                # Reclaimed after its last attempt's worker died: stop within the budget.
                self._finish_failed(session, job, ExportErrorCode.LEASE_EXPIRED.value, now)
                session.commit()
                return ExportRunResult(job.id, ExportOutcome.FAILED, job.last_error_code)
            payload = self._payload(session, job)
            token = uuid.uuid4()
            job.status = ExportJobStatus.RUNNING.value
            job.attempt_count += 1
            job.locked_at = now
            job.lease_token = token
            claimed = _Claimed(job.id, token, payload)
            session.commit()
        logger.info("Claimed export job %s", claimed.job_id)
        return claimed

    def _payload(self, session: Session, job: ExportJob) -> ApprovedExpenseClaim:
        org = job.organization_id
        claims = ExpenseClaimRepository(session)
        claim = claims.get(org, job.claim_id)
        if (
            claim is None
            or claim.decided_at is None
            or claim.total_amount is None
            or claim.currency is None
        ):
            raise RuntimeError(f"Export job {job.id} has no approved report.")
        categories = ExpenseCategoryRepository(session)
        receipts = ReceiptRepository(session)
        lines: list[ApprovedExpenseLine] = []
        for item in claims.items(org, claim.id):
            category = categories.get(org, item.category_id) if item.category_id else None
            receipt = receipts.get(org, item.receipt_id)
            if (
                category is None
                or receipt is None
                or item.merchant is None
                or item.transaction_date is None
                or item.amount is None
                or item.currency is None
                or item.business_purpose is None
            ):
                raise RuntimeError(f"Report {claim.id} has an incomplete expense {item.draft_id}.")
            lines.append(
                ApprovedExpenseLine(
                    draft_id=item.draft_id,
                    merchant=item.merchant,
                    transaction_date=item.transaction_date,
                    amount=Money(item.amount, item.currency),
                    category_code=category.code,
                    category_name=category.name,
                    category_external_mapping=dict(category.external_mapping_json),
                    business_purpose=item.business_purpose,
                    project_code=item.project_code,
                    client_name=item.client_name,
                    receipt_id=receipt.id,
                    receipt_sha256=receipt.sha256,
                )
            )
        return ApprovedExpenseClaim(
            claim_id=claim.id,
            organization_id=org,
            idempotency_key=job.idempotency_key,
            employee_user_id=claim.employee_user_id,
            title=claim.title,
            total=Money(claim.total_amount, claim.currency),
            approved_at=claim.decided_at,
            lines=tuple(lines),
        )

    def _locked(self, session: Session, claimed: _Claimed) -> tuple[ExpenseClaim, ExportJob] | None:
        """Claim first, then job (lock order). None if our lease was lost."""
        org = claimed.payload.organization_id
        claim = ExpenseClaimRepository(session).get(org, claimed.payload.claim_id, for_update=True)
        job = ExportJobRepository(session).lock_attempt(claimed.job_id, claimed.lease_token)
        if claim is None or job is None:
            return None
        return claim, job

    def _succeed(self, claimed: _Claimed, reference: str) -> ExportRunResult:
        now = self._clock()
        with self._session_factory() as session:
            locked = self._locked(session, claimed)
            if locked is None:
                return self._lease_lost(claimed)
            claim, job = locked
            job.status = ExportJobStatus.SUCCEEDED.value
            job.external_reference = reference
            job.completed_at = now
            job.lease_token = None
            job.last_error_code = None
            transition(claim, ClaimStatus.EXPORTED)
            _audit(
                session,
                claim,
                AuditAction.EXPENSE_CLAIM_EXPORTED,
                ActorType.SYSTEM,
                None,
                None,
                {
                    "export_job_id": str(job.id),
                    "adapter_type": job.adapter_type,
                    "external_reference": reference,
                    "attempt": job.attempt_count,
                },
            )
            session.commit()
        logger.info("Export job %s succeeded", claimed.job_id)
        return ExportRunResult(claimed.job_id, ExportOutcome.SUCCEEDED)

    def _fail_attempt(self, claimed: _Claimed, code: str, *, retryable: bool) -> ExportRunResult:
        now = self._clock()
        with self._session_factory() as session:
            locked = self._locked(session, claimed)
            if locked is None:
                return self._lease_lost(claimed)
            claim, job = locked
            if retryable and job.attempt_count < self._policy.max_attempts:
                delay = self._policy.retry_base_seconds * 2 ** (job.attempt_count - 1)
                job.status = ExportJobStatus.RETRY_WAIT.value
                job.available_at = now + timedelta(seconds=delay)
                job.lease_token = None
                job.last_error_code = code
                session.commit()
                logger.info("Export job %s will retry (%s)", claimed.job_id, code)
                return ExportRunResult(claimed.job_id, ExportOutcome.RETRY_SCHEDULED, code)
            self._finish_failed(session, job, code, now, claim)
            session.commit()
        logger.warning("Export job %s failed (%s)", claimed.job_id, code)
        return ExportRunResult(claimed.job_id, ExportOutcome.FAILED, code)

    def _finish_failed(
        self,
        session: Session,
        job: ExportJob,
        code: str,
        now: datetime,
        claim: ExpenseClaim | None = None,
    ) -> None:
        if claim is None:
            claim = ExpenseClaimRepository(session).get(
                job.organization_id, job.claim_id, for_update=True
            )
            if claim is None:
                raise RuntimeError(f"Export job {job.id} has no claim.")
        job.status = ExportJobStatus.FAILED.value
        job.last_error_code = code
        job.completed_at = now
        job.lease_token = None
        transition(claim, ClaimStatus.EXPORT_FAILED)
        _audit(
            session,
            claim,
            AuditAction.EXPENSE_CLAIM_EXPORT_FAILED,
            ActorType.SYSTEM,
            None,
            None,
            {
                "export_job_id": str(job.id),
                "adapter_type": job.adapter_type,
                "error_code": code,
                "attempts": job.attempt_count,
            },
        )
        ClaimWorkflow(session).notify(
            claim, NotificationEvent.EXPORT_FAILED, now, role=Role.FINANCE.value
        )

    def _lease_lost(self, claimed: _Claimed) -> ExportRunResult:
        # Another worker reclaimed the job; it resends with the same idempotency key.
        logger.warning("Export job %s lease lost; result discarded", claimed.job_id)
        return ExportRunResult(claimed.job_id, ExportOutcome.LEASE_LOST)
