"""Test doubles for the AI boundary. No network, no paid calls."""

import copy
import json
from collections.abc import Callable, Iterable
from typing import Any

from app.ai.providers.base import (
    ClassificationPrompt,
    ExtractionPrompt,
    ModelCallMetadata,
    ProviderOutput,
    ReceiptDocument,
)

_VALID_OUTPUT: dict[str, Any] = {
    "merchant": "Acme Bistro",
    "transaction_date": "2026-10-10",
    "total": {"amount": "48.27", "currency": "USD"},
    "tax": {"amount": "3.27", "currency": "USD"},
    "tip": {"amount": "8.00", "currency": "USD"},
    "receipt_number": "ABC-123",
    "payment_hint": "Visa ending 1234",
    "line_items": [
        {"description": "Pasta", "quantity": "2", "amount": {"amount": "37.00", "currency": "USD"}}
    ],
    "confidence": {
        "merchant": 0.98,
        "transaction_date": 0.96,
        "total": 0.99,
        "tax": 0.95,
        "tip": 0.9,
        "receipt_number": 0.9,
    },
}


def valid_output(**overrides: Any) -> dict[str, Any]:
    """A schema-valid model output (DESIGN.md §2 example), with top-level keys overridden."""
    output = copy.deepcopy(_VALID_OUTPUT)
    output.update(overrides)
    return output


def metadata(provider: str = "scripted", model: str = "scripted-model") -> ModelCallMetadata:
    return ModelCallMetadata(
        provider=provider,
        model=model,
        latency_ms=12,
        input_tokens=1000,
        output_tokens=200,
        request_id="req_test",
    )


Step = dict[str, Any] | str | Exception


class ScriptedProvider:
    """Plays back a script: a dict (serialized as JSON), a raw string, or an exception to raise.
    The last step repeats once the script is exhausted. Records every call."""

    def __init__(self, steps: Iterable[Step], name: str = "scripted") -> None:
        self._steps = list(steps)
        if not self._steps:
            raise ValueError("ScriptedProvider needs at least one step.")
        self._name = name
        self.calls: list[tuple[ReceiptDocument, ExtractionPrompt]] = []

    @property
    def name(self) -> str:
        return self._name

    @property
    def model(self) -> str:
        return "scripted-model"

    def extract_receipt(
        self, document: ReceiptDocument, prompt: ExtractionPrompt
    ) -> ProviderOutput:
        self.calls.append((document, prompt))
        index = min(len(self.calls), len(self._steps)) - 1
        step = self._steps[index]
        if isinstance(step, Exception):
            raise step
        raw = step if isinstance(step, str) else json.dumps(step)
        return ProviderOutput(raw_json=raw, metadata=metadata(self._name, self.model))


def category_output(
    code: str | None = "MEALS", confidence: float | None = 0.93, rationale: str | None = None
) -> dict[str, Any]:
    return {
        "category_code": code,
        "confidence": confidence,
        "rationale": rationale or "Restaurant receipt with food items.",
    }


CategorizationStep = dict[str, Any] | str | Exception | Callable[[ClassificationPrompt], Any]


class ScriptedCategorizationProvider:
    """Like ScriptedProvider, for categorization. A callable step runs mid-call (to simulate
    something happening while the model is working) and its return value is the step."""

    def __init__(self, steps: Iterable[CategorizationStep]) -> None:
        self._steps = list(steps)
        if not self._steps:
            raise ValueError("ScriptedCategorizationProvider needs at least one step.")
        self.calls: list[ClassificationPrompt] = []

    @property
    def name(self) -> str:
        return "scripted"

    @property
    def model(self) -> str:
        return "scripted-model"

    def categorize_expense(self, prompt: ClassificationPrompt) -> ProviderOutput:
        self.calls.append(prompt)
        step = self._steps[min(len(self.calls), len(self._steps)) - 1]
        if callable(step):
            step = step(prompt)
        if isinstance(step, Exception):
            raise step
        raw = step if isinstance(step, str) else json.dumps(step)
        return ProviderOutput(raw_json=raw, metadata=metadata("scripted", self.model))
