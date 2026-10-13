import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.audit.events import ActorType
from app.domain.expenses.categories import CategorySource
from app.domain.expenses.drafts import DraftStatus
from app.persistence.db import Base, utcnow


def _values(enum: type[Any]) -> str:
    return ", ".join(f"'{member.value}'" for member in enum)


class ExpenseDraft(Base):
    """The employee-reviewable expense for one receipt. Mutable; every change bumps `version`
    and appends an immutable `expense_draft_revisions` snapshot."""

    __tablename__ = "expense_drafts"
    __table_args__ = (
        # One draft per receipt: re-running extraction never forks a second draft.
        UniqueConstraint("receipt_id", name="uq_expense_drafts_receipt_id"),
        Index(
            "ix_expense_drafts_org_employee_created_at",
            "organization_id",
            "employee_user_id",
            "created_at",
        ),
        # Duplicate detection looks up earlier drafts with the same amount (Phase 4).
        Index("ix_expense_drafts_org_currency_amount", "organization_id", "currency", "amount"),
        CheckConstraint(f"status IN ({_values(DraftStatus)})", name="status_valid"),
        CheckConstraint(
            f"category_source IN ({_values(CategorySource)})", name="category_source_valid"
        ),
        CheckConstraint(
            "(category_id IS NULL) = (category_source IS NULL)", name="category_has_source"
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_iso"),
        CheckConstraint("(amount IS NULL) = (currency IS NULL)", name="amount_has_currency"),
        CheckConstraint(
            "amount IS NULL OR (abs(amount) < 1e12 AND scale(amount) <= 4)",
            name="amount_bounded",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    employee_user_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    receipt_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("receipts.id"))
    # The extraction the draft was prefilled from (its evidence).
    extraction_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("receipt_extractions.id"))
    status: Mapped[str] = mapped_column(String(16))
    version: Mapped[int] = mapped_column(Integer)

    merchant: Mapped[str | None] = mapped_column(String(200))
    transaction_date: Mapped[date | None] = mapped_column(Date)
    # Unconstrained NUMERIC keeps the scale as entered, like receipt_extractions.
    amount: Mapped[Decimal | None] = mapped_column(Numeric())
    currency: Mapped[str | None] = mapped_column(String(3))
    category_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("expense_categories.id"))
    category_source: Mapped[str | None] = mapped_column(String(16))
    business_purpose: Mapped[str | None] = mapped_column(String(500))
    project_code: Mapped[str | None] = mapped_column(String(64))
    client_name: Mapped[str | None] = mapped_column(String(200))

    # {"merchant": "EXTRACTION" | "EMPLOYEE", "transaction_date": ..., "amount": ...}
    field_sources_json: Mapped[dict[str, str]] = mapped_column(JSONB)
    issues_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    validation_config_version: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ExpenseDraftRevision(Base):
    """Full snapshot of a draft at one version, with who made the change (NFR-005: user changes
    must be reconstructable). Immutable: a database trigger (migration 0004) rejects UPDATE and
    DELETE."""

    __tablename__ = "expense_draft_revisions"
    __table_args__ = (
        UniqueConstraint("draft_id", "version", name="uq_expense_draft_revisions_draft_version"),
        CheckConstraint(f"actor_type IN ({_values(ActorType)})", name="actor_type_valid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    draft_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("expense_drafts.id"))
    version: Mapped[int] = mapped_column(Integer)
    actor_type: Mapped[str] = mapped_column(String(16))
    actor_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    changed_fields_json: Mapped[list[str]] = mapped_column(JSONB)
    snapshot_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
