"""Wire schema for model output. This is the only door from a model into the domain.

Validation is strict: every key is required (unknown values must be explicit nulls), unknown
keys are rejected, amounts must be decimal strings (never JSON numbers, which would pass
through binary floats), and dates must be ISO `YYYY-MM-DD`. Card numbers are redacted as part
of validation, so an unmasked value never exists in a validated object.
"""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.domain.expenses.categories import CATEGORY_CODE_PATTERN
from app.domain.money import Money, is_iso_currency
from app.domain.receipts.extraction import ExtractedReceipt, ExtractionField, LineItem
from app.security.redaction import redact_card_numbers, redact_payment_hint

_DECIMAL_PATTERN = r"^-?\d{1,12}(\.\d{1,4})?$"

DecimalString = Annotated[str, StringConstraints(pattern=_DECIMAL_PATTERN)]
Confidence = Annotated[float, Field(ge=0.0, le=1.0)]


def _clean_text(value: str | None) -> str | None:
    """Collapse whitespace (including newlines and tabs); empty becomes null."""
    if value is None:
        return None
    collapsed = " ".join(value.split())
    return collapsed or None


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class MoneyOutput(_Strict):
    amount: DecimalString = Field(
        description='Decimal string with "." as separator, no symbols or thousands separators, '
        'e.g. "1234.50".'
    )
    currency: str = Field(description="ISO-4217 currency code, e.g. USD, EUR, JPY.")

    @field_validator("currency")
    @classmethod
    def _iso_currency(cls, value: str) -> str:
        code = value.strip().upper()
        if not is_iso_currency(code):
            raise ValueError("currency must be an ISO-4217 code")
        return code

    def to_domain(self) -> Money:
        return Money(Decimal(self.amount), self.currency)


class LineItemOutput(_Strict):
    description: Annotated[str, StringConstraints(max_length=300)] | None
    quantity: DecimalString | None
    amount: MoneyOutput | None = Field(description="Line total as printed.")

    @field_validator("description")
    @classmethod
    def _description(cls, value: str | None) -> str | None:
        cleaned = _clean_text(value)
        return redact_card_numbers(cleaned) if cleaned is not None else None


class ConfidenceOutput(_Strict):
    """Probability (0-1) that each extracted value is correct; null when the value is null."""

    merchant: Confidence | None
    transaction_date: Confidence | None
    total: Confidence | None
    tax: Confidence | None
    tip: Confidence | None
    receipt_number: Confidence | None


class ReceiptExtractionOutput(_Strict):
    model_config = ConfigDict(title="ReceiptExtraction")

    merchant: Annotated[str, StringConstraints(max_length=200)] | None = Field(
        description="Merchant or vendor name as printed."
    )
    transaction_date: date | None = Field(description="Purchase date, YYYY-MM-DD.")
    total: MoneyOutput | None = Field(description="Final amount charged, including tax and tip.")
    tax: MoneyOutput | None
    tip: MoneyOutput | None
    receipt_number: Annotated[str, StringConstraints(max_length=64)] | None = Field(
        description="Receipt, invoice or order number as printed."
    )
    payment_hint: Annotated[str, StringConstraints(max_length=100)] | None = Field(
        description='Payment method as printed, e.g. "Visa ending 1234". At most the last four '
        "digits of a card number."
    )
    line_items: list[LineItemOutput] = Field(max_length=200)
    confidence: ConfidenceOutput

    @field_validator("merchant")
    @classmethod
    def _merchant(cls, value: str | None) -> str | None:
        cleaned = _clean_text(value)
        return redact_card_numbers(cleaned) if cleaned is not None else None

    @field_validator("receipt_number")
    @classmethod
    def _receipt_number(cls, value: str | None) -> str | None:
        # Not redacted: order numbers are often 13+ digits and are a duplicate-detection signal.
        return _clean_text(value)

    @field_validator("payment_hint")
    @classmethod
    def _payment_hint(cls, value: str | None) -> str | None:
        cleaned = _clean_text(value)
        return redact_payment_hint(cleaned) if cleaned is not None else None

    def to_domain(self) -> ExtractedReceipt:
        confidence = {
            ExtractionField(name): value
            for name, value in self.confidence.model_dump().items()
            if value is not None
        }
        return ExtractedReceipt(
            merchant=self.merchant,
            transaction_date=self.transaction_date,
            total=self.total.to_domain() if self.total else None,
            tax=self.tax.to_domain() if self.tax else None,
            tip=self.tip.to_domain() if self.tip else None,
            receipt_number=self.receipt_number,
            payment_hint=self.payment_hint,
            line_items=tuple(
                LineItem(
                    description=item.description,
                    quantity=Decimal(item.quantity) if item.quantity is not None else None,
                    amount=item.amount.to_domain() if item.amount else None,
                )
                for item in self.line_items
            ),
            confidence=confidence,
        )


def receipt_extraction_json_schema() -> dict[str, Any]:
    return ReceiptExtractionOutput.model_json_schema()


class CategorizationOutput(_Strict):
    model_config = ConfigDict(title="ExpenseCategorization")

    category_code: Annotated[str, StringConstraints(pattern=CATEGORY_CODE_PATTERN)] | None = Field(
        description="Code of the single best-fitting category from the list, or null if none fits."
    )
    confidence: Confidence | None = Field(
        description="Probability from 0 to 1 that the category is correct; null with no category."
    )
    rationale: Annotated[str, StringConstraints(max_length=300)] | None = Field(
        description="One short sentence naming the evidence used."
    )

    @field_validator("rationale")
    @classmethod
    def _rationale(cls, value: str | None) -> str | None:
        cleaned = _clean_text(value)
        return redact_card_numbers(cleaned) if cleaned is not None else None


def categorization_json_schema(category_codes: Sequence[str]) -> dict[str, Any]:
    """The output schema for one request, with `category_code` restricted to the organization's
    active codes so constrained decoding can't produce an invented category. Validation still
    checks membership: a provider may ignore the schema."""
    schema = CategorizationOutput.model_json_schema()
    field = schema["properties"]["category_code"]
    schema["properties"]["category_code"] = {
        "anyOf": [{"type": "string", "enum": list(category_codes)}, {"type": "null"}],
        "description": field["description"],
    }
    return schema
