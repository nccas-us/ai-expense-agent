import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Index, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.persistence.db import Base, utcnow


class AuditEvent(Base):
    """Append-only. A database trigger (migration 0002) rejects UPDATE and DELETE, so
    immutability does not depend on every code path behaving."""

    __tablename__ = "audit_events"
    __table_args__ = (
        Index(
            "ix_audit_events_org_entity_created_at",
            "organization_id",
            "entity_type",
            "entity_id",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    actor_type: Mapped[str] = mapped_column(String(16))
    actor_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    action: Mapped[str] = mapped_column(String(64))
    entity_type: Mapped[str] = mapped_column(String(64))
    entity_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    request_id: Mapped[str | None] = mapped_column(String(128))
    # Sanitized metadata only: IDs, sizes, hashes, flags. Never receipt contents or tokens.
    event_metadata: Mapped[dict[str, Any]] = mapped_column("metadata_json", JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
