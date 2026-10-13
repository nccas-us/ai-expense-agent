import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.processing.jobs import JobStatus
from app.persistence.db import Base, utcnow

_STATUSES = ", ".join(f"'{status.value}'" for status in JobStatus)


class ProcessingJob(Base):
    """Durable job record (docs/ARCHITECTURE.md §8), run by `python -m app.worker` (ADR-010)."""

    __tablename__ = "processing_jobs"
    __table_args__ = (
        # One job per (type, entity): retries reuse the job and bump attempt_count, so a retried
        # upload or re-enqueue can never fan out into parallel extractions of the same receipt.
        UniqueConstraint(
            "organization_id",
            "job_type",
            "entity_id",
            name="uq_processing_jobs_organization_id_job_type_entity_id",
        ),
        Index("ix_processing_jobs_status_available_at", "status", "available_at"),
        CheckConstraint(f"status IN ({_STATUSES})", name="status_valid"),
        CheckConstraint("attempt_count >= 0", name="attempt_count_non_negative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    job_type: Mapped[str] = mapped_column(String(64))
    entity_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    status: Mapped[str] = mapped_column(String(16))
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    # Version of the entity this run is for, when the job can be re-armed for a newer version
    # (EXPENSE_CATEGORIZATION after a merchant change). Part of the fencing token with
    # attempt_count, so re-arming may reset attempt_count without letting a stale run finish.
    # Null for RECEIPT_EXTRACTION.
    entity_version: Mapped[int | None] = mapped_column(Integer)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
