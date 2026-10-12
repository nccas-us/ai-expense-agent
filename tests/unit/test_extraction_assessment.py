import dataclasses
from datetime import date
from decimal import Decimal

import pytest

from app.domain.money import Money
from app.domain.receipts.extraction import (
    DEFAULT_EXTRACTION_VALIDATION,
    ExtractedReceipt,
    ExtractionField,
    ExtractionIssue,
    ExtractionIssueCode,
    ExtractionStatus,
    assess_extraction,
)

TODAY = date(2026, 10, 12)
CONFIG = DEFAULT_EXTRACTION_VALIDATION
F = ExtractionField
C = ExtractionIssueCode


def _usd(amount: str) -> Money:
    return Money(Decimal(amount), "USD")


def _receipt(**changes: object) -> ExtractedReceipt:
    base = ExtractedReceipt(
        merchant="Acme Bistro",
        transaction_date=date(2026, 10, 10),
        total=_usd("48.27"),
        tax=_usd("3.27"),
        tip=_usd("8.00"),
        receipt_number="ABC-123",
        payment_hint="Visa ending 1234",
        line_items=(),
        confidence={
            F.MERCHANT: 0.98,
            F.TRANSACTION_DATE: 0.96,
            F.TOTAL: 0.99,
            F.TAX: 0.95,
            F.TIP: 0.9,
        },
    )
    return dataclasses.replace(base, **changes)  # type: ignore[arg-type]


def _codes(receipt: ExtractedReceipt) -> list[tuple[ExtractionIssueCode, ExtractionField | None]]:
    return [(i.code, i.field) for i in assess_extraction(receipt, CONFIG, TODAY).issues]


def test_clean_receipt_is_complete() -> None:
    assessment = assess_extraction(_receipt(), CONFIG, TODAY)
    assert assessment.status is ExtractionStatus.COMPLETE
    assert assessment.issues == ()


@pytest.mark.parametrize("field", [F.MERCHANT, F.TRANSACTION_DATE, F.TOTAL])
def test_missing_required_field_needs_review(field: ExtractionField) -> None:
    receipt = _receipt(**{field.value: None})
    assessment = assess_extraction(receipt, CONFIG, TODAY)
    assert assessment.status is ExtractionStatus.NEEDS_REVIEW
    assert (C.MISSING_REQUIRED_FIELD, field) in _codes(receipt)


@pytest.mark.parametrize("field", [F.TAX, F.TIP])
def test_missing_optional_field_is_fine(field: ExtractionField) -> None:
    assert _codes(_receipt(**{field.value: None})) == []


def test_missing_required_field_is_not_also_reported_as_low_confidence() -> None:
    assert _codes(_receipt(total=None)) == [(C.MISSING_REQUIRED_FIELD, F.TOTAL)]


def test_confidence_at_threshold_passes_and_just_below_fails() -> None:
    at = _receipt(confidence={**_receipt().confidence, F.TOTAL: CONFIG.min_confidence})
    below = _receipt(confidence={**_receipt().confidence, F.TOTAL: CONFIG.min_confidence - 0.001})
    assert _codes(at) == []
    issues = assess_extraction(below, CONFIG, TODAY).issues
    assert issues == (
        ExtractionIssue(
            C.LOW_CONFIDENCE,
            F.TOTAL,
            {"confidence": CONFIG.min_confidence - 0.001, "threshold": CONFIG.min_confidence},
        ),
    )


def test_missing_confidence_counts_as_low() -> None:
    confidence = {k: v for k, v in _receipt().confidence.items() if k is not F.MERCHANT}
    assert _codes(_receipt(confidence=confidence)) == [(C.LOW_CONFIDENCE, F.MERCHANT)]


def test_low_confidence_on_optional_amount_is_flagged() -> None:
    receipt = _receipt(confidence={**_receipt().confidence, F.TIP: 0.4})
    assert _codes(receipt) == [(C.LOW_CONFIDENCE, F.TIP)]


def test_receipt_number_confidence_is_not_checked() -> None:
    assert _codes(_receipt(confidence={**_receipt().confidence, F.RECEIPT_NUMBER: 0.1})) == []


@pytest.mark.parametrize("amount", ["0.00", "-12.00"])
def test_non_positive_total_needs_review(amount: str) -> None:
    assert (C.NON_POSITIVE_TOTAL, F.TOTAL) in _codes(_receipt(total=_usd(amount)))


def test_negative_tax_is_flagged() -> None:
    assert (C.NEGATIVE_AMOUNT, F.TAX) in _codes(_receipt(tax=_usd("-1.00")))


def test_tax_in_other_currency_is_flagged_not_converted() -> None:
    issues = assess_extraction(_receipt(tax=Money(Decimal("3.27"), "EUR")), CONFIG, TODAY).issues
    assert issues == (
        ExtractionIssue(C.CURRENCY_MISMATCH, F.TAX, {"currency": "EUR", "total_currency": "USD"}),
    )


def test_tax_plus_tip_equal_to_total_is_consistent() -> None:
    assert _codes(_receipt(total=_usd("11.27"))) == []


def test_tax_plus_tip_exceeding_total_needs_review() -> None:
    issues = assess_extraction(_receipt(total=_usd("11.26")), CONFIG, TODAY).issues
    assert issues == (
        ExtractionIssue(C.AMOUNTS_EXCEED_TOTAL, F.TOTAL, {"components": "11.27", "total": "11.26"}),
    )


def test_date_tolerates_one_day_of_timezone_skew() -> None:
    assert _codes(_receipt(transaction_date=date(2026, 10, 13))) == []
    assert _codes(_receipt(transaction_date=date(2026, 10, 14))) == [
        (C.DATE_IN_FUTURE, F.TRANSACTION_DATE)
    ]


def test_implausibly_old_date_needs_review() -> None:
    assert _codes(_receipt(transaction_date=date(2000, 1, 1))) == []
    assert _codes(_receipt(transaction_date=date(1999, 12, 31))) == [
        (C.DATE_IMPLAUSIBLE, F.TRANSACTION_DATE)
    ]


def test_multiple_issues_are_all_reported() -> None:
    receipt = _receipt(merchant=None, total=_usd("0.00"), tax=Money(Decimal("1"), "EUR"))
    codes = {code for code, _ in _codes(receipt)}
    assert codes == {
        C.MISSING_REQUIRED_FIELD,
        C.NON_POSITIVE_TOTAL,
        C.CURRENCY_MISMATCH,
        C.AMOUNTS_EXCEED_TOTAL,
    }
