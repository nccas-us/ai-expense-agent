import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.persistence.db import Base, utcnow


class Receipt(Base):
    __tablename__ = "receipts"
    __table_args__ = (
        # Exact-duplicate lookups are always organization-scoped (FR-005).
        Index("ix_receipts_organization_id_sha256", "organization_id", "sha256"),
        Index(
            "ix_receipts_organization_id_owner_user_id_created_at",
            "organization_id",
            "owner_user_id",
            "created_at",
        ),
        # Postgres treats NULLs as distinct, so uploads without a key never collide.
        UniqueConstraint(
            "organization_id",
            "owner_user_id",
            "idempotency_key",
            name="uq_receipts_organization_id_owner_user_id_idempotency_key",
        ),
        CheckConstraint("size_bytes > 0", name="size_bytes_positive"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    object_key: Mapped[str] = mapped_column(String(255), unique=True)
    content_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    upload_status: Mapped[str] = mapped_column(String(32))
    idempotency_key: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
