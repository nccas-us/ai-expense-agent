"""Expense draft content and its deterministic assessment (FR-003, Phase 3).

A draft starts from an extraction and is corrected by the employee. Each money/date/merchant
field records whether its value came from the extraction or the employee. Extraction warnings
(low confidence, inconsistent amounts) stay on the draft until the employee confirms or
corrects the field they concern; checks on the current values are always re-run.
"""

import dataclasses
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum

from app.domain.money import Money
from app.domain.receipts.extraction import ExtractionField, ExtractionIssue, ExtractionIssueCode


class DraftStatus(StrEnum):
    # Submission (Phase 5) adds states after READY; the employee can edit in both of these.
    NEEDS_INFO = "NEEDS_INFO"
    READY = "READY"


class DraftField(StrEnum):
    MERCHANT = "merchant"
    TRANSACTION_DATE = "transaction_date"
    AMOUNT = "amount"
    CATEGORY = "category"
    BUSINESS_PURPOSE = "business_purpose"
    PROJECT_CODE = "project_code"
    CLIENT_NAME = "client_name"


# Fields whose change invalidates downstream evidence (categorization now; duplicate and policy
# results from Phase 4).
MATERIAL_FIELDS = frozenset(
    {DraftField.MERCHANT, DraftField.TRANSACTION_DATE, DraftField.AMOUNT, DraftField.CATEGORY}
)


class FieldSource(StrEnum):
    EXTRACTION = "EXTRACTION"
    EMPLOYEE = "EMPLOYEE"


# Fields prefilled from the extraction, and so carrying a source.
SOURCED_FIELDS = (DraftField.MERCHANT, DraftField.TRANSACTION_DATE, DraftField.AMOUNT)


class DraftIssueCode(StrEnum):
    MISSING_REQUIRED_FIELD = "MISSING_REQUIRED_FIELD"
    NON_POSITIVE_AMOUNT = "NON_POSITIVE_AMOUNT"
    DATE_IN_FUTURE = "DATE_IN_FUTURE"
    DATE_IMPLAUSIBLE = "DATE_IMPLAUSIBLE"
    # Carried over from the extraction until the employee confirms or corrects the field.
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    CURRENCY_MISMATCH = "CURRENCY_MISMATCH"
    AMOUNTS_EXCEED_TOTAL = "AMOUNTS_EXCEED_TOTAL"
    NEGATIVE_AMOUNT = "NEGATIVE_AMOUNT"


# Extraction issues that need a human to confirm the value. Others (missing fields, bad totals,
# dates) are recomputed from the draft's current values instead, so they are not carried over.
_CARRIED_EXTRACTION_ISSUES = {
    ExtractionIssueCode.LOW_CONFIDENCE: DraftIssueCode.LOW_CONFIDENCE,
    ExtractionIssueCode.CURRENCY_MISMATCH: DraftIssueCode.CURRENCY_MISMATCH,
    ExtractionIssueCode.AMOUNTS_EXCEED_TOTAL: DraftIssueCode.AMOUNTS_EXCEED_TOTAL,
    ExtractionIssueCode.NEGATIVE_AMOUNT: DraftIssueCode.NEGATIVE_AMOUNT,
}

# Tax and tip only matter to the draft through the total they are part of.
_DRAFT_FIELD_FOR_EXTRACTION_FIELD = {
    ExtractionField.MERCHANT: DraftField.MERCHANT,
    ExtractionField.TRANSACTION_DATE: DraftField.TRANSACTION_DATE,
    ExtractionField.TOTAL: DraftField.AMOUNT,
    ExtractionField.TAX: DraftField.AMOUNT,
    ExtractionField.TIP: DraftField.AMOUNT,
}


@dataclass(frozen=True)
class DraftContent:
    merchant: str | None
    transaction_date: date | None
    amount: Money | None
    category_id: uuid.UUID | None
    business_purpose: str | None
    project_code: str | None
    client_name: str | None


@dataclass(frozen=True)
class DraftIssue:
    code: DraftIssueCode
    field: DraftField | None
    # JSON-safe values only (persisted and returned by the API).
    details: Mapping[str, str | float | None] = dataclasses.field(default_factory=dict)


@dataclass(frozen=True)
class DraftValidationConfig:
    """Versioned like the extraction rules. Per-category required fields (attendees, client)
    arrive with the policy engine in Phase 4."""

    version: str
    required_fields: frozenset[DraftField]
    earliest_plausible_date: date
    future_tolerance_days: int


DEFAULT_DRAFT_VALIDATION = DraftValidationConfig(
    version="expense-draft-validation-v1",
    required_fields=frozenset(
        {
            DraftField.MERCHANT,
            DraftField.TRANSACTION_DATE,
            DraftField.AMOUNT,
            DraftField.CATEGORY,
            DraftField.BUSINESS_PURPOSE,
        }
    ),
    earliest_plausible_date=date(2000, 1, 1),
    future_tolerance_days=1,
)


@dataclass(frozen=True)
class DraftAssessment:
    status: DraftStatus
    issues: tuple[DraftIssue, ...]


_CONTENT_ATTRIBUTE = {DraftField.CATEGORY: "category_id"}


def _value(content: DraftContent, name: DraftField) -> object:
    return getattr(content, _CONTENT_ATTRIBUTE.get(name, name.value))


def assess_draft(
    content: DraftContent,
    sources: Mapping[DraftField, FieldSource],
    extraction_issues: Sequence[ExtractionIssue],
    config: DraftValidationConfig,
    today: date,
) -> DraftAssessment:
    issues: list[DraftIssue] = []

    for name in sorted(config.required_fields):
        if _value(content, name) is None:
            issues.append(DraftIssue(DraftIssueCode.MISSING_REQUIRED_FIELD, name))

    if content.amount is not None and content.amount.amount <= 0:
        issues.append(DraftIssue(DraftIssueCode.NON_POSITIVE_AMOUNT, DraftField.AMOUNT))

    when = content.transaction_date
    if when is not None and when > today + timedelta(days=config.future_tolerance_days):
        issues.append(DraftIssue(DraftIssueCode.DATE_IN_FUTURE, DraftField.TRANSACTION_DATE))
    elif when is not None and when < config.earliest_plausible_date:
        issues.append(DraftIssue(DraftIssueCode.DATE_IMPLAUSIBLE, DraftField.TRANSACTION_DATE))

    issues.extend(_unconfirmed_extraction_issues(sources, extraction_issues))

    status = DraftStatus.NEEDS_INFO if issues else DraftStatus.READY
    return DraftAssessment(status=status, issues=tuple(issues))


def _unconfirmed_extraction_issues(
    sources: Mapping[DraftField, FieldSource], extraction_issues: Sequence[ExtractionIssue]
) -> list[DraftIssue]:
    carried: list[DraftIssue] = []
    for issue in extraction_issues:
        code = _CARRIED_EXTRACTION_ISSUES.get(issue.code)
        if code is None or issue.field is None:
            continue
        field = _DRAFT_FIELD_FOR_EXTRACTION_FIELD.get(issue.field)
        # The employee confirmed or replaced the value, so the model's doubt no longer applies.
        if field is None or sources.get(field) != FieldSource.EXTRACTION:
            continue
        details = {**issue.details, "extraction_field": issue.field.value}
        carried.append(DraftIssue(code, field, details))
    return carried
