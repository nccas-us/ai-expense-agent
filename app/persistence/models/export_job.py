import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.expenses.exports import ExportJobStatus
from app.persistence.db import Base, utcnow

_STATUSES = ", ".join(f"'{status.value}'" for status in ExportJobStatus)


class ExportJob(Base):
    """Export of one approved claim to one target (ADR-016). Leased like processing jobs; a
    worker finishes an attempt only if `lease_token` is still its own (fencing)."""

    __tablename__ = "export_jobs"
    __table_args__ = (
        # One export per claim and target, whatever the retries.
        UniqueConstraint(
            "organization_id",
            "adapter_type",
            "idempotency_key",
            name="uq_export_jobs_org_adapter_idempotency_key",
        ),
        Index(
            "ix_export_jobs_adapter_status_available_at", "adapter_type", "status", "available_at"
        ),
        Index("ix_export_jobs_org_claim", "organization_id", "claim_id"),
        CheckConstraint(f"status IN ({_STATUSES})", name="status_valid"),
        CheckConstraint("attempt_count >= 0", name="attempt_count_non_negative"),
        CheckConstraint(
            "(status = 'SUCCEEDED') = (external_reference IS NOT NULL)",
            name="reference_iff_succeeded",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    claim_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("expense_claims.id"))
    adapter_type: Mapped[str] = mapped_column(String(32))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16))
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    external_reference: Mapped[str | None] = mapped_column(String(128))
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
