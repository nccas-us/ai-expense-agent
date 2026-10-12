from decimal import Decimal

import pytest

from app.domain.money import Money, is_iso_currency
from app.security.redaction import redact_card_numbers, redact_payment_hint


@pytest.mark.parametrize("code", ["USD", "EUR", "JPY", "GBP", "CHF"])
def test_known_currencies(code: str) -> None:
    assert is_iso_currency(code)


@pytest.mark.parametrize("code", ["usd", "US", "USDX", "XYZ", "", "$"])
def test_unknown_or_malformed_currencies(code: str) -> None:
    assert not is_iso_currency(code)


def test_money_rejects_float_amount() -> None:
    with pytest.raises(TypeError):
        Money(12.5, "USD")  # type: ignore[arg-type]


@pytest.mark.parametrize("amount", [Decimal("NaN"), Decimal("Infinity")])
def test_money_rejects_non_finite_amount(amount: Decimal) -> None:
    with pytest.raises(ValueError, match="finite"):
        Money(amount, "USD")


def test_money_rejects_unknown_currency() -> None:
    with pytest.raises(ValueError, match="ISO-4217"):
        Money(Decimal("1.00"), "ABC")


@pytest.mark.parametrize(
    ("hint", "expected"),
    [
        ("Visa ending 1234", "Visa ending 1234"),
        ("Visa 4111 1111 1111 1234", "Visa ****1234"),
        ("MC 5500-0000-0000-0004", "MC ****0004"),
        ("Card 4111111111111111", "Card ****1111"),
        ("Amex ***********1005", "Amex ***********1005"),
        ("Cash", "Cash"),
        ("Acct 12345 auth 987", "Acct ****2345 auth 987"),
    ],
)
def test_payment_hint_keeps_at_most_last_four_digits(hint: str, expected: str) -> None:
    assert redact_payment_hint(hint) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Paid with 4111 1111 1111 1111 thanks", "Paid with ****1111 thanks"),
        ("Table 12, 2 guests", "Table 12, 2 guests"),
        ("Order 1234567890", "Order 1234567890"),  # 10 digits: not card-length
        ("Phone 555-123-4567", "Phone 555-123-4567"),
    ],
)
def test_card_numbers_masked_in_free_text(text: str, expected: str) -> None:
    assert redact_card_numbers(text) == expected
