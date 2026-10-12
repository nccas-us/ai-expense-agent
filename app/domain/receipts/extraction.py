"""Extracted receipt fields and their deterministic assessment (DESIGN.md §2 Step 3).

The assessment never repairs data. It reports machine-readable issues, and any issue puts the
extraction in NEEDS_REVIEW so a human clarifies it (FR-003).
"""

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum

from app.domain.money import Money


class ExtractionField(StrEnum):
    MERCHANT = "merchant"
    TRANSACTION_DATE = "transaction_date"
    TOTAL = "total"
    TAX = "tax"
    TIP = "tip"
    RECEIPT_NUMBER = "receipt_number"


@dataclass(frozen=True)
class LineItem:
    description: str | None
    quantity: Decimal | None
    amount: Money | None


@dataclass(frozen=True)
class ExtractedReceipt:
    """Schema-validated, normalized and redacted model output. `payment_hint` is already
    masked; `confidence` has no entry for a field the model gave no confidence for."""

    merchant: str | None
    transaction_date: date | None
    total: Money | None
    tax: Money | None
    tip: Money | None
    receipt_number: str | None
    payment_hint: str | None
    line_items: tuple[LineItem, ...]
    confidence: Mapping[ExtractionField, float]


class ExtractionStatus(StrEnum):
    COMPLETE = "COMPLETE"
    NEEDS_REVIEW = "NEEDS_REVIEW"


class ExtractionIssueCode(StrEnum):
    MISSING_REQUIRED_FIELD = "MISSING_REQUIRED_FIELD"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    NON_POSITIVE_TOTAL = "NON_POSITIVE_TOTAL"
    NEGATIVE_AMOUNT = "NEGATIVE_AMOUNT"
    CURRENCY_MISMATCH = "CURRENCY_MISMATCH"
    AMOUNTS_EXCEED_TOTAL = "AMOUNTS_EXCEED_TOTAL"
    DATE_IN_FUTURE = "DATE_IN_FUTURE"
    DATE_IMPLAUSIBLE = "DATE_IMPLAUSIBLE"


@dataclass(frozen=True)
class ExtractionIssue:
    code: ExtractionIssueCode
    field: ExtractionField | None
    # JSON-safe values only (persisted and returned by the API).
    details: Mapping[str, str | float | None] = dataclasses.field(default_factory=dict)


@dataclass(frozen=True)
class ExtractionValidationConfig:
    """Versioned so every stored assessment records which rules produced it. Lives in code for
    Phase 2; moves to versioned configuration data with the policy engine (Phase 4)."""

    version: str
    min_confidence: float
    required_fields: frozenset[ExtractionField]
    confidence_checked_fields: frozenset[ExtractionField]
    earliest_plausible_date: date
    # Receipts are dated in local time while `today` is UTC, so allow a day of skew.
    future_tolerance_days: int


# Initial, uncalibrated threshold. It only routes to review; nothing is auto-processed yet.
DEFAULT_EXTRACTION_VALIDATION = ExtractionValidationConfig(
    version="extraction-validation-v1",
    min_confidence=0.85,
    required_fields=frozenset(
        {ExtractionField.MERCHANT, ExtractionField.TRANSACTION_DATE, ExtractionField.TOTAL}
    ),
    confidence_checked_fields=frozenset(
        {
            ExtractionField.MERCHANT,
            ExtractionField.TRANSACTION_DATE,
            ExtractionField.TOTAL,
            ExtractionField.TAX,
            ExtractionField.TIP,
        }
    ),
    earliest_plausible_date=date(2000, 1, 1),
    future_tolerance_days=1,
)


@dataclass(frozen=True)
class ExtractionAssessment:
    status: ExtractionStatus
    issues: tuple[ExtractionIssue, ...]


def _value(receipt: ExtractedReceipt, name: ExtractionField) -> object:
    return getattr(receipt, name.value)


def assess_extraction(
    receipt: ExtractedReceipt, config: ExtractionValidationConfig, today: date
) -> ExtractionAssessment:
    issues: list[ExtractionIssue] = []

    for name in sorted(config.required_fields):
        if _value(receipt, name) is None:
            issues.append(ExtractionIssue(ExtractionIssueCode.MISSING_REQUIRED_FIELD, name))

    for name in sorted(config.confidence_checked_fields):
        if _value(receipt, name) is None:
            continue
        confidence = receipt.confidence.get(name)
        # A missing confidence counts as low: absence of evidence is not high confidence.
        if confidence is None or confidence < config.min_confidence:
            issues.append(
                ExtractionIssue(
                    ExtractionIssueCode.LOW_CONFIDENCE,
                    name,
                    {"confidence": confidence, "threshold": config.min_confidence},
                )
            )

    issues.extend(_amount_issues(receipt))
    issues.extend(_date_issues(receipt, config, today))

    status = ExtractionStatus.NEEDS_REVIEW if issues else ExtractionStatus.COMPLETE
    return ExtractionAssessment(status=status, issues=tuple(issues))


def _amount_issues(receipt: ExtractedReceipt) -> list[ExtractionIssue]:
    issues: list[ExtractionIssue] = []
    total = receipt.total
    if total is not None and total.amount <= 0:
        issues.append(
            ExtractionIssue(ExtractionIssueCode.NON_POSITIVE_TOTAL, ExtractionField.TOTAL)
        )

    parts = ((ExtractionField.TAX, receipt.tax), (ExtractionField.TIP, receipt.tip))
    for name, money in parts:
        if money is None:
            continue
        if money.amount < 0:
            issues.append(ExtractionIssue(ExtractionIssueCode.NEGATIVE_AMOUNT, name))
        if total is not None and money.currency != total.currency:
            issues.append(
                ExtractionIssue(
                    ExtractionIssueCode.CURRENCY_MISMATCH,
                    name,
                    {"currency": money.currency, "total_currency": total.currency},
                )
            )

    if total is not None:
        same_currency = [m for _, m in parts if m is not None and m.currency == total.currency]
        component_sum = sum((m.amount for m in same_currency), Decimal(0))
        # Tax and tip are components of the total; together they can't exceed it.
        if same_currency and component_sum > total.amount:
            issues.append(
                ExtractionIssue(
                    ExtractionIssueCode.AMOUNTS_EXCEED_TOTAL,
                    ExtractionField.TOTAL,
                    {"components": str(component_sum), "total": str(total.amount)},
                )
            )
    return issues


def _date_issues(
    receipt: ExtractedReceipt, config: ExtractionValidationConfig, today: date
) -> list[ExtractionIssue]:
    when = receipt.transaction_date
    if when is None:
        return []
    if when > today + timedelta(days=config.future_tolerance_days):
        return [
            ExtractionIssue(ExtractionIssueCode.DATE_IN_FUTURE, ExtractionField.TRANSACTION_DATE)
        ]
    if when < config.earliest_plausible_date:
        return [
            ExtractionIssue(ExtractionIssueCode.DATE_IMPLAUSIBLE, ExtractionField.TRANSACTION_DATE)
        ]
    return []
