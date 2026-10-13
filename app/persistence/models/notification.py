import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.approvals.notifications import NotificationEvent, NotificationStatus
from app.persistence.db import Base, utcnow


def _values(enum: type[NotificationEvent] | type[NotificationStatus]) -> str:
    return ", ".join(f"'{member.value}'" for member in enum)


class NotificationOutbox(Base):
    """A notification written in the same transaction as the state change it reports, then
    delivered by the worker (at least once). Holds IDs only, never claim content."""

    __tablename__ = "notification_outbox"
    __table_args__ = (
        Index("ix_notification_outbox_status_available_at", "status", "available_at"),
        CheckConstraint(f"event_type IN ({_values(NotificationEvent)})", name="event_type_valid"),
        CheckConstraint(f"status IN ({_values(NotificationStatus)})", name="status_valid"),
        CheckConstraint(
            "(recipient_user_id IS NULL) <> (recipient_role IS NULL)", name="one_recipient"
        ),
        CheckConstraint("attempt_count >= 0", name="attempt_count_non_negative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    event_type: Mapped[str] = mapped_column(String(32))
    recipient_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    recipient_role: Mapped[str | None] = mapped_column(String(16))
    claim_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("expense_claims.id"))
    approval_request_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("approval_requests.id")
    )
    status: Mapped[str] = mapped_column(String(16))
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
