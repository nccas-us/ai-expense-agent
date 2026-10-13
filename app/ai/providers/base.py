"""Provider-neutral contracts for receipt extraction and expense categorization (ADR-003,
ADR-009, ADR-013).

Providers return the model's raw JSON text, unvalidated. Validation happens once, in
`app.ai.extractor`, so no provider can let unchecked output into the domain. Nothing outside
`app/ai/providers/` may import a vendor SDK.
"""

from dataclasses import dataclass
from typing import Any, Protocol

from app.domain.receipts.file_types import ReceiptFileType


@dataclass(frozen=True)
class ReceiptDocument:
    content: bytes
    media_type: ReceiptFileType


@dataclass(frozen=True)
class ExtractionPrompt:
    version: str
    system: str
    instruction: str
    output_schema: dict[str, Any]


@dataclass(frozen=True)
class ModelCallMetadata:
    provider: str
    model: str
    latency_ms: int
    input_tokens: int | None
    output_tokens: int | None
    request_id: str | None


@dataclass(frozen=True)
class ProviderOutput:
    raw_json: str
    metadata: ModelCallMetadata


class ReceiptExtractionProvider(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def model(self) -> str: ...

    def extract_receipt(
        self, document: ReceiptDocument, prompt: ExtractionPrompt
    ) -> ProviderOutput:
        """Raises AIProviderUnavailable (retryable), AIProviderError, ReceiptNotProcessable
        or AIOutputInvalid (incomplete/refused output). Never logs document content."""
        ...


@dataclass(frozen=True)
class ClassificationPrompt:
    """A text-only structured-output request. `user_text` carries untrusted data (merchant
    names, line items) already escaped and delimited by the prompt module; providers send it as
    is and never interpolate anything else."""

    version: str
    system: str
    user_text: str
    output_schema: dict[str, Any]


class ExpenseCategorizationProvider(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def model(self) -> str: ...

    def categorize_expense(self, prompt: ClassificationPrompt) -> ProviderOutput:
        """Same error contract as `extract_receipt`. Never logs prompt content."""
        ...


class AIProvider(ReceiptExtractionProvider, ExpenseCategorizationProvider, Protocol):
    """What the worker builds: one configured provider serving both tasks."""
