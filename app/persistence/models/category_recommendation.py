import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.expenses.categories import RecommendationSource
from app.persistence.db import Base, utcnow

_SOURCES = ", ".join(f"'{source.value}'" for source in RecommendationSource)


class CategoryRecommendation(Base):
    """One category recommendation for a draft version, deterministic or AI (FR-004). Immutable
    evidence: a database trigger (migration 0004) rejects UPDATE and DELETE. `applied` records
    whether it set the draft's category."""

    __tablename__ = "category_recommendations"
    __table_args__ = (
        Index(
            "ix_category_recommendations_org_draft_created_at",
            "organization_id",
            "draft_id",
            "created_at",
        ),
        CheckConstraint(f"source IN ({_SOURCES})", name="source_valid"),
        CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)",
            name="confidence_range",
        ),
        # A deterministic recommendation always names its mapping; an AI one names its model.
        CheckConstraint(
            "source <> 'MERCHANT_MAPPING' OR merchant_mapping_id IS NOT NULL",
            name="mapping_has_rule",
        ),
        CheckConstraint(
            "source <> 'AI' OR (provider IS NOT NULL AND model IS NOT NULL "
            "AND prompt_version IS NOT NULL)",
            name="ai_has_provenance",
        ),
        CheckConstraint("NOT applied OR category_id IS NOT NULL", name="applied_has_category"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    draft_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("expense_drafts.id"))
    # Draft version the recommendation was computed for.
    draft_version: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(16))
    # Null when the classifier found no fitting category.
    category_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("expense_categories.id"))
    confidence: Mapped[float | None] = mapped_column(Float)
    applied: Mapped[bool] = mapped_column(Boolean)
    # No FK: a mapping may be deleted later, and this row must survive as evidence.
    merchant_mapping_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    # Short model-written reason (redacted, length-bounded). Never hidden reasoning.
    rationale: Mapped[str | None] = mapped_column(String(300))
    config_version: Mapped[str] = mapped_column(String(64))

    provider: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(128))
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    model_request_id: Mapped[str | None] = mapped_column(String(128))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
