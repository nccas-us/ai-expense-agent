"""Deterministic offline provider for local development (AI_PROVIDER=mock).

Returns the same synthetic extraction for every document, and for categorization the first
offered category at a confidence below the auto-apply threshold (so it is shown, never
applied). Recorded under provider "mock" so it can never be mistaken for a real model.
Settings refuse it in production.
"""

import json

from app.ai.providers.base import (
    ClassificationPrompt,
    ExtractionPrompt,
    ModelCallMetadata,
    ProviderOutput,
    ReceiptDocument,
)

PROVIDER_NAME = "mock"
MOCK_MODEL = "mock-receipt-v1"
MOCK_CATEGORY_CONFIDENCE = 0.5

MOCK_EXTRACTION: dict[str, object] = {
    "merchant": "Mock Merchant",
    "transaction_date": "2026-01-15",
    "total": {"amount": "42.50", "currency": "USD"},
    "tax": {"amount": "3.50", "currency": "USD"},
    "tip": None,
    "receipt_number": "MOCK-0001",
    "payment_hint": "Visa ending 0000",
    "line_items": [
        {
            "description": "Mock item",
            "quantity": "1",
            "amount": {"amount": "39.00", "currency": "USD"},
        }
    ],
    "confidence": {
        "merchant": 0.99,
        "transaction_date": 0.99,
        "total": 0.99,
        "tax": 0.95,
        "tip": None,
        "receipt_number": 0.9,
    },
}


class MockReceiptProvider:
    @property
    def name(self) -> str:
        return PROVIDER_NAME

    @property
    def model(self) -> str:
        return MOCK_MODEL

    def extract_receipt(
        self, document: ReceiptDocument, prompt: ExtractionPrompt
    ) -> ProviderOutput:
        return _output(MOCK_EXTRACTION)

    def categorize_expense(self, prompt: ClassificationPrompt) -> ProviderOutput:
        # The offered codes are the enum in the per-request schema.
        codes = prompt.output_schema["properties"]["category_code"]["anyOf"][0]["enum"]
        return _output(
            {
                "category_code": codes[0],
                "confidence": MOCK_CATEGORY_CONFIDENCE,
                "rationale": "Mock recommendation: first offered category.",
            }
        )


def _output(body: dict[str, object]) -> ProviderOutput:
    return ProviderOutput(
        raw_json=json.dumps(body),
        metadata=ModelCallMetadata(
            provider=PROVIDER_NAME,
            model=MOCK_MODEL,
            latency_ms=0,
            input_tokens=None,
            output_tokens=None,
            request_id=None,
        ),
    )
