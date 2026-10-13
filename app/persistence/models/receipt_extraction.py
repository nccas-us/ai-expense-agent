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
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.receipts.extraction import ExtractionStatus
from app.persistence.db import Base, utcnow

_STATUSES = ", ".join(f"'{status.value}'" for status in ExtractionStatus)
# Unconstrained NUMERIC keeps the scale the receipt printed ("12.50" stays 12.50, JPY "1280"
# stays 1280); a fixed scale would pad every amount. Bounds are enforced by CHECKs below,
# matching the extraction schema (12 integer digits, 4 decimals).
_MONEY = Numeric()


def _amount_bounded(column: str) -> CheckConstraint:
    return CheckConstraint(
        f"{column} IS NULL OR (abs({column}) < 1e12 AND scale({column}) <= 4)",
        name=f"{column}_bounded",
    )


class ReceiptExtraction(Base):
    """One successful, schema-validated extraction of a receipt. Immutable evidence: a database
    trigger (migration 0003) rejects UPDATE and DELETE. Employee corrections (Phase 3) live on
    the expense draft, not here."""

    __tablename__ = "receipt_extractions"
    __table_args__ = (
        Index(
            "ix_receipt_extractions_org_receipt_created_at",
            "organization_id",
            "receipt_id",
            "created_at",
        ),
        # Duplicate detection looks up earlier receipts by number (Phase 4).
        Index("ix_receipt_extractions_org_receipt_number", "organization_id", "receipt_number"),
        CheckConstraint(f"status IN ({_STATUSES})", name="status_valid"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_iso"),
        CheckConstraint("tax_currency ~ '^[A-Z]{3}$'", name="tax_currency_iso"),
        CheckConstraint("tip_currency ~ '^[A-Z]{3}$'", name="tip_currency_iso"),
        # An amount never exists without its currency (DATA_MODEL §1).
        CheckConstraint("(total_amount IS NULL) = (currency IS NULL)", name="total_has_currency"),
        CheckConstraint("(tax_amount IS NULL) = (tax_currency IS NULL)", name="tax_has_currency"),
        CheckConstraint("(tip_amount IS NULL) = (tip_currency IS NULL)", name="tip_has_currency"),
        _amount_bounded("total_amount"),
        _amount_bounded("tax_amount"),
        _amount_bounded("tip_amount"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    receipt_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("receipts.id"))
    processing_job_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("processing_jobs.id"))

    provider: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(128))
    prompt_version: Mapped[str] = mapped_column(String(64))
    validation_config_version: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))

    merchant: Mapped[str | None] = mapped_column(String(200))
    transaction_date: Mapped[date | None] = mapped_column(Date)
    total_amount: Mapped[Decimal | None] = mapped_column(_MONEY)
    currency: Mapped[str | None] = mapped_column(String(3))
    tax_amount: Mapped[Decimal | None] = mapped_column(_MONEY)
    tax_currency: Mapped[str | None] = mapped_column(String(3))
    tip_amount: Mapped[Decimal | None] = mapped_column(_MONEY)
    tip_currency: Mapped[str | None] = mapped_column(String(3))
    receipt_number: Mapped[str | None] = mapped_column(String(64))
    payment_hint_redacted: Mapped[str | None] = mapped_column(String(100))

    line_items_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    confidence_json: Mapped[dict[str, float]] = mapped_column(JSONB)
    issues_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    # Schema-validated and redacted model output, kept as evidence (never hidden reasoning).
    raw_structured_output_json: Mapped[dict[str, Any]] = mapped_column(JSONB)

    model_request_id: Mapped[str | None] = mapped_column(String(128))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
