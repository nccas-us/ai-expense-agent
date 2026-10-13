import uuid
from datetime import datetime

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.domain.processing.jobs import JobStatus, JobType
from app.persistence.models import ProcessingJob


class ProcessingJobRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, job: ProcessingJob) -> None:
        self._session.add(job)

    def get(self, organization_id: uuid.UUID, job_id: uuid.UUID) -> ProcessingJob | None:
        return self._session.scalar(
            select(ProcessingJob).where(
                ProcessingJob.organization_id == organization_id, ProcessingJob.id == job_id
            )
        )

    def get_for_entity(
        self,
        organization_id: uuid.UUID,
        job_type: JobType,
        entity_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> ProcessingJob | None:
        query = select(ProcessingJob).where(
            ProcessingJob.organization_id == organization_id,
            ProcessingJob.job_type == job_type,
            ProcessingJob.entity_id == entity_id,
        )
        if for_update:
            query = query.with_for_update()
        return self._session.scalar(query)

    # Worker queue operations. These are the only queries not scoped to one organization: the
    # worker is a system process serving every tenant, and each job carries its organization_id,
    # which all subsequent reads use.

    def lock_next_runnable(
        self, job_type: JobType, *, now: datetime, lease_expired_before: datetime
    ) -> ProcessingJob | None:
        """Row-lock the next job that is due, or RUNNING with an expired lease (its worker died).
        SKIP LOCKED lets concurrent workers each take a different job without blocking."""
        return self._session.scalar(
            select(ProcessingJob)
            .where(
                ProcessingJob.job_type == job_type,
                or_(
                    and_(
                        ProcessingJob.status.in_([JobStatus.PENDING, JobStatus.RETRY_WAIT]),
                        ProcessingJob.available_at <= now,
                    ),
                    and_(
                        ProcessingJob.status == JobStatus.RUNNING,
                        ProcessingJob.locked_at < lease_expired_before,
                    ),
                ),
            )
            .order_by(ProcessingJob.available_at, ProcessingJob.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )

    def lock_running_attempt(
        self, job_id: uuid.UUID, attempt: int, entity_version: int | None = None
    ) -> ProcessingJob | None:
        """Row-lock the job only if it is still RUNNING the given attempt for the given entity
        version. (`attempt_count`, `entity_version`) is the fencing token: if the lease expired
        and another worker reclaimed the job, or the job was re-armed for a newer entity
        version, this returns None and the stale worker's result is discarded."""
        version_matches = (
            ProcessingJob.entity_version.is_(None)
            if entity_version is None
            else ProcessingJob.entity_version == entity_version
        )
        return self._session.scalar(
            select(ProcessingJob)
            .where(
                ProcessingJob.id == job_id,
                ProcessingJob.status == JobStatus.RUNNING,
                ProcessingJob.attempt_count == attempt,
                version_matches,
            )
            .with_for_update()
        )
