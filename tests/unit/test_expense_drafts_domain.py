import uuid
from datetime import date
from decimal import Decimal

import pytest

from app.domain.expenses.categories import is_category_code, normalize_merchant
from app.domain.expenses.drafts import (
    DEFAULT_DRAFT_VALIDATION,
    DraftAssessment,
    DraftContent,
    DraftField,
    DraftIssueCode,
    DraftStatus,
    FieldSource,
    assess_draft,
)
from app.domain.money import Money
from app.domain.receipts.extraction import ExtractionField, ExtractionIssue, ExtractionIssueCode

TODAY = date(2026, 10, 12)
EXTRACTED = {
    field: FieldSource.EXTRACTION
    for field in (DraftField.MERCHANT, DraftField.TRANSACTION_DATE, DraftField.AMOUNT)
}
CONFIRMED = {field: FieldSource.EMPLOYEE for field in EXTRACTED}


def content(**overrides: object) -> DraftContent:
    values: dict[str, object] = {
        "merchant": "Acme Bistro",
        "transaction_date": date(2026, 10, 10),
        "amount": Money(Decimal("48.27"), "USD"),
        "category_id": uuid.uuid4(),
        "business_purpose": "Client lunch",
        "project_code": None,
        "client_name": None,
    }
    values.update(overrides)
    return DraftContent(**values)  # type: ignore[arg-type]


def codes(assessment: DraftAssessment) -> list[tuple[str, str | None]]:
    issues = assessment.issues
    return [(i.code.value, i.field.value if i.field else None) for i in issues]


def low_confidence(field: ExtractionField) -> ExtractionIssue:
    return ExtractionIssue(
        ExtractionIssueCode.LOW_CONFIDENCE, field, {"confidence": 0.62, "threshold": 0.85}
    )


class TestAssessDraft:
    def test_complete_draft_is_ready(self) -> None:
        result = assess_draft(content(), EXTRACTED, [], DEFAULT_DRAFT_VALIDATION, TODAY)
        assert (result.status, result.issues) == (DraftStatus.READY, ())

    def test_every_required_field_is_reported_when_missing(self) -> None:
        empty = content(
            merchant=None,
            transaction_date=None,
            amount=None,
            category_id=None,
            business_purpose=None,
        )
        result = assess_draft(empty, EXTRACTED, [], DEFAULT_DRAFT_VALIDATION, TODAY)
        assert result.status is DraftStatus.NEEDS_INFO
        assert sorted(codes(result)) == sorted(
            ("MISSING_REQUIRED_FIELD", field)
            for field in ("merchant", "transaction_date", "amount", "category", "business_purpose")
        )

    def test_project_and_client_are_optional(self) -> None:
        result = assess_draft(content(), CONFIRMED, [], DEFAULT_DRAFT_VALIDATION, TODAY)
        assert result.status is DraftStatus.READY

    @pytest.mark.parametrize("amount", ["0", "-5.00"])
    def test_non_positive_amount(self, amount: str) -> None:
        draft = content(amount=Money(Decimal(amount), "USD"))
        result = assess_draft(draft, CONFIRMED, [], DEFAULT_DRAFT_VALIDATION, TODAY)
        assert codes(result) == [("NON_POSITIVE_AMOUNT", "amount")]

    @pytest.mark.parametrize(
        ("when", "expected"),
        [
            (date(2026, 10, 13), []),  # one day of timezone tolerance
            (date(2026, 10, 14), [("DATE_IN_FUTURE", "transaction_date")]),
            (date(1999, 12, 31), [("DATE_IMPLAUSIBLE", "transaction_date")]),
            (date(2000, 1, 1), []),
        ],
    )
    def test_date_bounds(self, when: date, expected: list[tuple[str, str]]) -> None:
        result = assess_draft(
            content(transaction_date=when), CONFIRMED, [], DEFAULT_DRAFT_VALIDATION, TODAY
        )
        assert codes(result) == expected

    def test_employee_dates_are_checked_too(self) -> None:
        # Employee-entered values get the same deterministic checks as extracted ones.
        result = assess_draft(
            content(transaction_date=date(2030, 1, 1)),
            CONFIRMED,
            [],
            DEFAULT_DRAFT_VALIDATION,
            TODAY,
        )
        assert codes(result) == [("DATE_IN_FUTURE", "transaction_date")]


class TestExtractionWarnings:
    def test_low_confidence_is_carried_while_the_value_is_unconfirmed(self) -> None:
        issues = [low_confidence(ExtractionField.TRANSACTION_DATE)]
        result = assess_draft(content(), EXTRACTED, issues, DEFAULT_DRAFT_VALIDATION, TODAY)
        assert result.status is DraftStatus.NEEDS_INFO
        [issue] = result.issues
        assert (issue.code, issue.field) == (
            DraftIssueCode.LOW_CONFIDENCE,
            DraftField.TRANSACTION_DATE,
        )
        assert issue.details == {
            "confidence": 0.62,
            "threshold": 0.85,
            "extraction_field": "transaction_date",
        }

    def test_confirmation_clears_only_that_field(self) -> None:
        issues = [
            low_confidence(ExtractionField.TRANSACTION_DATE),
            low_confidence(ExtractionField.MERCHANT),
        ]
        sources = {**EXTRACTED, DraftField.TRANSACTION_DATE: FieldSource.EMPLOYEE}
        result = assess_draft(content(), sources, issues, DEFAULT_DRAFT_VALIDATION, TODAY)
        assert codes(result) == [("LOW_CONFIDENCE", "merchant")]

    @pytest.mark.parametrize(
        "issue",
        [
            low_confidence(ExtractionField.TAX),
            low_confidence(ExtractionField.TIP),
            ExtractionIssue(ExtractionIssueCode.CURRENCY_MISMATCH, ExtractionField.TAX),
            ExtractionIssue(ExtractionIssueCode.AMOUNTS_EXCEED_TOTAL, ExtractionField.TOTAL),
            ExtractionIssue(ExtractionIssueCode.NEGATIVE_AMOUNT, ExtractionField.TIP),
        ],
    )
    def test_amount_warnings_attach_to_the_amount(self, issue: ExtractionIssue) -> None:
        result = assess_draft(content(), EXTRACTED, [issue], DEFAULT_DRAFT_VALIDATION, TODAY)
        [(code, field)] = codes(result)
        assert (code, field) == (issue.code.value, "amount")
        confirmed = {**EXTRACTED, DraftField.AMOUNT: FieldSource.EMPLOYEE}
        assert (
            assess_draft(content(), confirmed, [issue], DEFAULT_DRAFT_VALIDATION, TODAY).issues
            == ()
        )

    @pytest.mark.parametrize(
        "issue",
        [
            ExtractionIssue(ExtractionIssueCode.MISSING_REQUIRED_FIELD, ExtractionField.MERCHANT),
            ExtractionIssue(ExtractionIssueCode.NON_POSITIVE_TOTAL, ExtractionField.TOTAL),
            ExtractionIssue(ExtractionIssueCode.DATE_IN_FUTURE, ExtractionField.TRANSACTION_DATE),
            low_confidence(ExtractionField.RECEIPT_NUMBER),
        ],
    )
    def test_value_checks_are_recomputed_not_carried(self, issue: ExtractionIssue) -> None:
        # The draft re-checks its own current values; a stale extraction verdict on a value
        # that is fine now (or not on the draft at all) must not linger.
        result = assess_draft(content(), EXTRACTED, [issue], DEFAULT_DRAFT_VALIDATION, TODAY)
        assert result.issues == ()


class TestMerchantNormalization:
    @pytest.mark.parametrize(
        ("raw", "key"),
        [
            ("Acme Bistro", "acme bistro"),
            ("ACME  BISTRO", "acme bistro"),
            ("Acme Bistro, Inc.", "acme bistro inc"),
            ("  Café Zoë  ", "café zoë"),
            ("ＡＣＭＥ", "acme"),  # noqa: RUF001 (full-width ACME folds to ASCII)
            ("Straße", "strasse"),
            ("!!!", ""),
        ],
    )
    def test_keys(self, raw: str, key: str) -> None:
        assert normalize_merchant(raw) == key

    def test_no_fuzzy_matching(self) -> None:
        assert normalize_merchant("Acme Bistro #12") != normalize_merchant("Acme Bistro")

    def test_key_is_bounded(self) -> None:
        assert len(normalize_merchant("a " * 500)) <= 200


@pytest.mark.parametrize(
    ("code", "valid"),
    [
        ("MEALS", True),
        ("TRAVEL_AIR", True),
        ("A1", True),
        ("meals", False),
        ("M", False),
        ("1MEALS", False),
        ("MEALS-2", False),
        ("A" * 33, False),
    ],
)
def test_category_codes(code: str, valid: bool) -> None:
    assert is_category_code(code) is valid
