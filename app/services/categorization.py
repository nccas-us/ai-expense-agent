"""Runs EXPENSE_CATEGORIZATION jobs: the AI fallback when no merchant mapping applies (ADR-013).

Same shape as the extraction runner (ADR-010): claim and commit, call the provider outside any
transaction, then finish only if the job is still on our (attempt_count, entity_version). The
job is re-armed when the employee changes the merchant, which bumps entity_version.

The result is always stored as a recommendation. It prefills the draft's category only when
the model is confident enough and the draft has no category yet, so it can never replace a
merchant mapping or the employee's choice.
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.orm import Session, sessionmaker

from app.ai.categorizer import CategorizationResult, ExpenseCategorizer
from app.ai.prompts.expense_categorization import CategorizationInput
from app.domain.audit.events import ActorType, AuditAction, EntityType
from app.domain.errors import AIOutputInvalid, AIProviderError, AIProviderUnavailable
from app.domain.expenses.categories import (
    CategorizationConfig,
    CategoryOption,
    CategorySource,
    RecommendationSource,
)
from app.domain.expenses.drafts import DraftField
from app.domain.processing.jobs import JobErrorCode, JobStatus, JobType
from app.persistence.db import utcnow
from app.persistence.models import (
    AuditEvent,
    CategoryRecommendation,
    ExpenseDraft,
    ProcessingJob,
)
from app.persistence.repositories.audit_events import AuditEventRepository
from app.persistence.repositories.expense_categories import ExpenseCategoryRepository
from app.persistence.repositories.expense_drafts import ExpenseDraftRepository
from app.persistence.repositories.processing_jobs import ProcessingJobRepository
from app.persistence.repositories.receipt_extractions import ReceiptExtractionRepository
from app.services.expense_drafts import DraftEngine
from app.services.extraction import JobOutcome, JobRunResult

logger = logging.getLogger(__name__)

_MAX_BACKOFF_SECONDS = 3600


@dataclass(frozen=True)
class CategorizationJobPolicy:
    max_attempts: int
    retry_base_seconds: int
    lease_seconds: int
    config: CategorizationConfig

    def backoff(self, attempt: int) -> timedelta:
        return timedelta(
            seconds=min(self.retry_base_seconds * 2 ** (attempt - 1), _MAX_BACKOFF_SECONDS)
        )


@dataclass(frozen=True)
class _ClaimedJob:
    job_id: uuid.UUID
    organization_id: uuid.UUID
    draft_id: uuid.UUID
    attempt: int
    entity_version: int
    # The draft version the input was read from (>= entity_version: edits that don't touch
    # the merchant bump the version without re-arming the job).
    draft_version: int
    data: CategorizationInput


class _AttemptFailed(Exception):
    def __init__(self, code: JobErrorCode, *, retryable: bool) -> None:
        super().__init__(code.value)
        self.code = code
        self.retryable = retryable


class ExpenseCategorizationJobRunner:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        categorizer: ExpenseCategorizer,
        policy: CategorizationJobPolicy,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._session_factory = session_factory
        self._categorizer = categorizer
        self._policy = policy
        self._clock = clock

    def run_next(self) -> JobRunResult | None:
        """Process one due job. Returns None when nothing is due."""
        claimed = self._claim()
        if claimed is None or isinstance(claimed, JobRunResult):
            return claimed
        try:
            result = self._categorize(claimed)
        except _AttemptFailed as failure:
            return self._fail_attempt(claimed, failure.code, retryable=failure.retryable)
        except Exception:
            logger.exception("Unexpected error in categorization job %s", claimed.job_id)
            return self._fail_attempt(claimed, JobErrorCode.INTERNAL_ERROR, retryable=True)
        return self._succeed(claimed, result)

    def _claim(self) -> _ClaimedJob | JobRunResult | None:
        now = self._clock()
        with self._session_factory() as session:
            jobs = ProcessingJobRepository(session)
            job = jobs.lock_next_runnable(
                JobType.EXPENSE_CATEGORIZATION,
                now=now,
                lease_expired_before=now - timedelta(seconds=self._policy.lease_seconds),
            )
            if job is None:
                return None
            if job.attempt_count >= self._policy.max_attempts:
                self._mark_failed(session, job, JobErrorCode.LEASE_EXPIRED)
                session.commit()
                return JobRunResult(job.id, JobOutcome.FAILED, JobErrorCode.LEASE_EXPIRED)
            if job.entity_version is None:
                raise RuntimeError(f"Categorization job {job.id} has no entity_version.")

            draft = ExpenseDraftRepository(session).get(job.organization_id, job.entity_id)
            data = self._input_for(session, job, draft) if draft is not None else None
            if data is None:
                # Draft gone or nothing left to classify against (e.g. every category was
                # deactivated). Not an error: the employee chooses the category.
                if draft is None:
                    self._mark_failed(session, job, JobErrorCode.EXPENSE_DRAFT_MISSING)
                    session.commit()
                    return JobRunResult(
                        job.id, JobOutcome.FAILED, JobErrorCode.EXPENSE_DRAFT_MISSING
                    )
                job.status = JobStatus.SUCCEEDED.value
                job.locked_at = None
                job.last_error_code = None
                session.commit()
                return JobRunResult(job.id, JobOutcome.SUCCEEDED)

            job.status = JobStatus.RUNNING.value
            job.attempt_count += 1
            job.locked_at = now
            claimed = _ClaimedJob(
                job_id=job.id,
                organization_id=job.organization_id,
                draft_id=job.entity_id,
                attempt=job.attempt_count,
                entity_version=job.entity_version,
                draft_version=draft.version if draft else job.entity_version,
                data=data,
            )
            session.commit()
        logger.info("Claimed categorization job %s (attempt %d)", claimed.job_id, claimed.attempt)
        return claimed

    def _input_for(
        self, session: Session, job: ProcessingJob, draft: ExpenseDraft
    ) -> CategorizationInput | None:
        config = self._policy.config
        categories = ExpenseCategoryRepository(session).list_categories(
            job.organization_id, active_only=True, limit=config.max_categories
        )
        extraction = ReceiptExtractionRepository(session).get(
            job.organization_id, draft.extraction_id
        )
        descriptions = tuple(
            item["description"]
            for item in (extraction.line_items_json if extraction else [])
            if item.get("description")
        )[: config.max_line_items]
        if not categories or (draft.merchant is None and not descriptions):
            return None
        return CategorizationInput(
            merchant=draft.merchant,
            line_item_descriptions=descriptions,
            categories=tuple(
                CategoryOption(code=c.code, name=c.name, description=c.description)
                for c in categories
            ),
        )

    def _categorize(self, claimed: _ClaimedJob) -> CategorizationResult:
        try:
            return self._categorizer.categorize(claimed.data)
        except (AIProviderUnavailable, AIOutputInvalid) as exc:
            raise _AttemptFailed(JobErrorCode(exc.code), retryable=True) from exc
        except AIProviderError as exc:
            raise _AttemptFailed(JobErrorCode(exc.code), retryable=False) from exc

    def _succeed(self, claimed: _ClaimedJob, result: CategorizationResult) -> JobRunResult:
        now = self._clock()
        config = self._policy.config
        with self._session_factory() as session:
            # Lock the draft before the job: the API's PATCH takes them in that order (draft,
            # then the job it re-arms), so the opposite order here could deadlock.
            drafts = ExpenseDraftRepository(session)
            draft = drafts.get(claimed.organization_id, claimed.draft_id, for_update=True)
            job = ProcessingJobRepository(session).lock_running_attempt(
                claimed.job_id, claimed.attempt, claimed.entity_version
            )
            if job is None:
                return self._lease_lost(claimed)
            if draft is None:
                self._mark_failed(session, job, JobErrorCode.EXPENSE_DRAFT_MISSING)
                session.commit()
                return JobRunResult(job.id, JobOutcome.FAILED, JobErrorCode.EXPENSE_DRAFT_MISSING)

            category = (
                ExpenseCategoryRepository(session).get_by_code(
                    claimed.organization_id, result.category_code
                )
                if result.category_code is not None
                else None
            )
            if category is not None and not category.active:
                category = None  # deactivated while the model was thinking
            applied = (
                category is not None
                and result.confidence is not None
                and result.confidence >= config.min_confidence
                # Never replace a mapping or the employee's choice.
                and draft.category_id is None
            )
            recommendation = CategoryRecommendation(
                id=uuid.uuid4(),
                organization_id=claimed.organization_id,
                draft_id=draft.id,
                draft_version=claimed.draft_version,
                source=RecommendationSource.AI.value,
                category_id=category.id if category else None,
                confidence=result.confidence,
                applied=applied,
                merchant_mapping_id=None,
                rationale=result.rationale,
                config_version=config.version,
                provider=result.metadata.provider,
                model=result.metadata.model,
                prompt_version=result.prompt_version,
                model_request_id=result.metadata.request_id,
                latency_ms=result.metadata.latency_ms,
                input_tokens=result.metadata.input_tokens,
                output_tokens=result.metadata.output_tokens,
            )
            drafts.add_recommendation(recommendation)

            engine = DraftEngine(session, categorization=config)
            if applied and category is not None:
                draft.category_id = category.id
                draft.category_source = CategorySource.AI.value
                draft.version += 1
                engine.reassess(draft, now.date())
                engine.record_revision(draft, ActorType.AI, None, [DraftField.CATEGORY])
            engine.audit_event(
                draft,
                AuditAction.EXPENSE_CATEGORY_RECOMMENDED,
                ActorType.AI,
                None,
                None,
                {
                    "recommendation_id": str(recommendation.id),
                    "processing_job_id": str(claimed.job_id),
                    "attempt": claimed.attempt,
                    "source": recommendation.source,
                    "category_id": str(category.id) if category else None,
                    "confidence": result.confidence,
                    "applied": applied,
                    "draft_version": draft.version,
                    "provider": result.metadata.provider,
                    "model": result.metadata.model,
                    "prompt_version": result.prompt_version,
                    "config_version": config.version,
                },
            )
            job.status = JobStatus.SUCCEEDED.value
            job.locked_at = None
            job.last_error_code = None
            session.commit()
        logger.info("Categorization job %s succeeded (applied: %s)", claimed.job_id, applied)
        return JobRunResult(claimed.job_id, JobOutcome.SUCCEEDED)

    def _fail_attempt(
        self, claimed: _ClaimedJob, code: JobErrorCode, *, retryable: bool
    ) -> JobRunResult:
        now = self._clock()
        with self._session_factory() as session:
            job = ProcessingJobRepository(session).lock_running_attempt(
                claimed.job_id, claimed.attempt, claimed.entity_version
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
            "Categorization job %s attempt %d failed: %s -> %s",
            claimed.job_id,
            claimed.attempt,
            code.value,
            outcome.value,
        )
        return JobRunResult(claimed.job_id, outcome, code)

    def _mark_failed(self, session: Session, job: ProcessingJob, code: JobErrorCode) -> None:
        # Not fatal for the draft: without a recommendation the employee picks the category.
        job.status = JobStatus.FAILED.value
        job.locked_at = None
        job.last_error_code = code.value
        provider = self._categorizer.provider
        AuditEventRepository(session).append(
            AuditEvent(
                id=uuid.uuid4(),
                organization_id=job.organization_id,
                actor_type=ActorType.SYSTEM.value,
                actor_id=None,
                action=AuditAction.EXPENSE_CATEGORIZATION_FAILED.value,
                entity_type=EntityType.EXPENSE_DRAFT.value,
                entity_id=job.entity_id,
                request_id=None,
                event_metadata={
                    "processing_job_id": str(job.id),
                    "attempts": job.attempt_count,
                    "draft_version": job.entity_version,
                    "error_code": code.value,
                    "provider": provider.name,
                    "model": provider.model,
                },
            )
        )

    def _lease_lost(self, claimed: _ClaimedJob) -> JobRunResult:
        logger.warning(
            "Categorization job %s attempt %d was superseded; result discarded",
            claimed.job_id,
            claimed.attempt,
        )
        return JobRunResult(claimed.job_id, JobOutcome.LEASE_LOST)
