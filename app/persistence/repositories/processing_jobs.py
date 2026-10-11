import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.processing.jobs import JobType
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
        self, organization_id: uuid.UUID, job_type: JobType, entity_id: uuid.UUID
    ) -> ProcessingJob | None:
        return self._session.scalar(
            select(ProcessingJob).where(
                ProcessingJob.organization_id == organization_id,
                ProcessingJob.job_type == job_type,
                ProcessingJob.entity_id == entity_id,
            )
        )
