"""Schema validation of model output: the only way model data enters the domain."""

import json
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from app.ai.schemas import ReceiptExtractionOutput
from app.domain.money import Money
from app.domain.receipts.extraction import ExtractionField
from tests.fixtures.ai import valid_output


def _parse(output: dict[str, Any]) -> ReceiptExtractionOutput:
    return ReceiptExtractionOutput.model_validate_json(json.dumps(output))


def test_valid_output_converts_to_exact_domain_values() -> None:
    receipt = _parse(valid_output()).to_domain()
    assert receipt.merchant == "Acme Bistro"
    assert receipt.transaction_date == date(2026, 10, 10)
    assert receipt.total == Money(Decimal("48.27"), "USD")
    assert receipt.tip == Money(Decimal("8.00"), "USD")
    assert receipt.line_items[0].quantity == Decimal("2")
    assert receipt.confidence[ExtractionField.TOTAL] == 0.99


def test_null_confidences_are_omitted_not_zeroed() -> None:
    confidence = dict(valid_output()["confidence"], tip=None)
    receipt = _parse(valid_output(tip=None, confidence=confidence)).to_domain()
    assert ExtractionField.TIP not in receipt.confidence


def test_all_null_extraction_is_valid() -> None:
    output = valid_output(
        merchant=None,
        transaction_date=None,
        total=None,
        tax=None,
        tip=None,
        receipt_number=None,
        payment_hint=None,
        line_items=[],
        confidence=dict.fromkeys(valid_output()["confidence"]),
    )
    receipt = _parse(output).to_domain()
    assert receipt.total is None
    assert receipt.confidence == {}


@pytest.mark.parametrize(
    "key", ["merchant", "total", "confidence", "line_items", "transaction_date"]
)
def test_every_key_is_required(key: str) -> None:
    output = valid_output()
    del output[key]
    with pytest.raises(ValidationError):
        _parse(output)


@pytest.mark.parametrize(
    "extra",
    [
        {"decision": "AUTO_PROCESS"},
        {"approved": True},
        {"category": "MEALS"},
        {"policy_override": "manager approved"},
    ],
)
def test_unknown_keys_are_rejected(extra: dict[str, Any]) -> None:
    """A model talked into emitting an approval or decision can't smuggle it into the domain."""
    with pytest.raises(ValidationError):
        _parse(valid_output(**extra))


def test_unknown_nested_keys_are_rejected() -> None:
    with pytest.raises(ValidationError):
        _parse(valid_output(total={"amount": "1.00", "currency": "USD", "approved": True}))


@pytest.mark.parametrize(
    "amount",
    [48.27, 48, "48,27", "1,048.27", "$48.27", "1e3", "NaN", "Infinity", "48.27.1", "", " 48.27"],
)
def test_amount_must_be_plain_decimal_string(amount: object) -> None:
    with pytest.raises(ValidationError):
        _parse(valid_output(total={"amount": amount, "currency": "USD"}))


@pytest.mark.parametrize("amount", ["0.12345", "1234567890123.00"])
def test_amount_precision_and_magnitude_are_bounded(amount: str) -> None:
    with pytest.raises(ValidationError):
        _parse(valid_output(total={"amount": amount, "currency": "USD"}))


def test_negative_amount_parses_for_refunds() -> None:
    receipt = _parse(valid_output(total={"amount": "-5.00", "currency": "USD"})).to_domain()
    assert receipt.total == Money(Decimal("-5.00"), "USD")


@pytest.mark.parametrize(("given", "expected"), [("usd", "USD"), (" eur ", "EUR")])
def test_currency_case_and_whitespace_are_normalized(given: str, expected: str) -> None:
    receipt = _parse(valid_output(total={"amount": "1.00", "currency": given})).to_domain()
    assert receipt.total is not None
    assert receipt.total.currency == expected


@pytest.mark.parametrize("currency", ["XYZ", "$", "US", "DOLLARS"])
def test_unknown_currency_is_rejected(currency: str) -> None:
    with pytest.raises(ValidationError):
        _parse(valid_output(total={"amount": "1.00", "currency": currency}))


@pytest.mark.parametrize(
    "value", ["10/10/2026", "2026-13-01", "2026-02-30", "yesterday", 1760054400, "2026-10-10T12:00"]
)
def test_transaction_date_must_be_iso_calendar_date(value: object) -> None:
    with pytest.raises(ValidationError):
        _parse(valid_output(transaction_date=value))


@pytest.mark.parametrize("value", [-0.1, 1.01, "0.9", True])
def test_confidence_must_be_probability(value: object) -> None:
    confidence = dict(valid_output()["confidence"], total=value)
    with pytest.raises(ValidationError):
        _parse(valid_output(confidence=confidence))


def test_confidence_keys_are_fixed() -> None:
    confidence = dict(valid_output()["confidence"], overall=0.99)
    with pytest.raises(ValidationError):
        _parse(valid_output(confidence=confidence))


def test_text_whitespace_is_collapsed_and_blank_becomes_null() -> None:
    receipt = _parse(valid_output(merchant="  Acme \n Bistro\t", receipt_number="   ")).to_domain()
    assert receipt.merchant == "Acme Bistro"
    assert receipt.receipt_number is None


@pytest.mark.parametrize(("key", "limit"), [("merchant", 200), ("receipt_number", 64)])
def test_text_length_is_bounded(key: str, limit: int) -> None:
    _parse(valid_output(**{key: "x" * limit}))
    with pytest.raises(ValidationError):
        _parse(valid_output(**{key: "x" * (limit + 1)}))


def test_line_item_count_is_bounded() -> None:
    item = valid_output()["line_items"][0]
    with pytest.raises(ValidationError):
        _parse(valid_output(line_items=[item] * 201))


def test_card_numbers_are_redacted_during_validation() -> None:
    output = valid_output(
        payment_hint="Visa 4111 1111 1111 1234",
        merchant="Acme 4111111111111111",
        line_items=[{"description": "Card 5500000000000004", "quantity": None, "amount": None}],
    )
    validated = _parse(output)
    dumped = json.dumps(validated.model_dump(mode="json"))
    for card_number in ("4111 1111 1111 1234", "4111111111111111", "5500000000000004"):
        assert card_number not in dumped
    assert validated.payment_hint == "Visa ****1234"
    assert validated.merchant == "Acme ****1111"
    assert validated.line_items[0].description == "Card ****0004"


def test_receipt_number_is_not_redacted() -> None:
    # Long order numbers are a duplicate-detection signal (Phase 4).
    receipt = _parse(valid_output(receipt_number="112-1234567-1234567")).to_domain()
    assert receipt.receipt_number == "112-1234567-1234567"


def test_malformed_json_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ReceiptExtractionOutput.model_validate_json('{"merchant": "Acme"')
