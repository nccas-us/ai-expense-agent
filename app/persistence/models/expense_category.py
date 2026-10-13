import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.expenses.categories import CATEGORY_CODE_PATTERN
from app.persistence.db import Base, utcnow


class ExpenseCategory(Base):
    """Organization-configured category. Deactivated rather than deleted: drafts, claims and
    recommendations keep referring to it."""

    __tablename__ = "expense_categories"
    __table_args__ = (
        UniqueConstraint("organization_id", "code", name="uq_expense_categories_org_code"),
        CheckConstraint(f"code ~ '{CATEGORY_CODE_PATTERN}'", name="code_format"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(100))
    # Shown to the AI classifier to explain what belongs in the category.
    description: Mapped[str | None] = mapped_column(String(300))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # ERP/accounting account mapping, owned by integration adapters (Phase 6).
    external_mapping_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class MerchantCategoryMapping(Base):
    """Deterministic merchant -> category rule, matched on the normalized merchant name."""

    __tablename__ = "merchant_category_mappings"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "merchant_key", name="uq_merchant_category_mappings_org_key"
        ),
        CheckConstraint("merchant_key <> ''", name="merchant_key_not_empty"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    merchant_key: Mapped[str] = mapped_column(String(200))
    category_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("expense_categories.id"))
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
