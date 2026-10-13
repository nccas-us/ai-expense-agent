import uuid
from datetime import datetime

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.domain.expenses.exports import ExportJobStatus
from app.persistence.models import ExportJob


class ExportJobRepository:
    """Every query takes organization_id, except the worker's claim of the next due job,
    which runs across organizations (and is scoped by adapter instead)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, job: ExportJob) -> None:
        self._session.add(job)

    def get(self, organization_id: uuid.UUID, job_id: uuid.UUID) -> ExportJob | None:
        return self._session.scalar(
            select(ExportJob).where(
                ExportJob.organization_id == organization_id, ExportJob.id == job_id
            )
        )

    def get_by_key(
        self,
        organization_id: uuid.UUID,
        adapter_type: str,
        idempotency_key: str,
        *,
        for_update: bool = False,
    ) -> ExportJob | None:
        query = select(ExportJob).where(
            ExportJob.organization_id == organization_id,
            ExportJob.adapter_type == adapter_type,
            ExportJob.idempotency_key == idempotency_key,
        )
        if for_update:
            query = query.with_for_update().execution_options(populate_existing=True)
        return self._session.scalar(query)

    def latest_for_claim(self, organization_id: uuid.UUID, claim_id: uuid.UUID) -> ExportJob | None:
        return self._session.scalar(
            select(ExportJob)
            .where(ExportJob.organization_id == organization_id, ExportJob.claim_id == claim_id)
            .order_by(ExportJob.created_at.desc(), ExportJob.id.desc())
            .limit(1)
        )

    def lock_next_runnable(
        self, adapter_type: str, *, now: datetime, lease_expired_before: datetime
    ) -> ExportJob | None:
        due = or_(
            and_(
                ExportJob.status.in_(
                    [ExportJobStatus.PENDING.value, ExportJobStatus.RETRY_WAIT.value]
                ),
                ExportJob.available_at <= now,
            ),
            # A worker died or hung mid-attempt.
            and_(
                ExportJob.status == ExportJobStatus.RUNNING.value,
                ExportJob.locked_at < lease_expired_before,
            ),
        )
        return self._session.scalar(
            select(ExportJob)
            .where(ExportJob.adapter_type == adapter_type, due)
            .order_by(ExportJob.available_at, ExportJob.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )

    def lock_attempt(self, job_id: uuid.UUID, lease_token: uuid.UUID) -> ExportJob | None:
        """The job, locked, only if this attempt still holds its lease (fencing)."""
        return self._session.scalar(
            select(ExportJob)
            .where(
                ExportJob.id == job_id,
                ExportJob.status == ExportJobStatus.RUNNING.value,
                ExportJob.lease_token == lease_token,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
