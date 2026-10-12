"""Receipt extraction at the AI boundary: provider call -> strict schema validation -> domain.

This is where untrusted model output becomes an `ExtractedReceipt`. Anything that fails the
schema raises AIOutputInvalid and never reaches the domain (Phase 2 exit criterion).
"""

from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from app.ai.prompts.receipt_extraction import RECEIPT_EXTRACTION_PROMPT
from app.ai.providers.base import (
    ExtractionPrompt,
    ModelCallMetadata,
    ReceiptDocument,
    ReceiptExtractionProvider,
)
from app.ai.schemas import ReceiptExtractionOutput
from app.domain.errors import AIOutputInvalid
from app.domain.receipts.extraction import ExtractedReceipt


@dataclass(frozen=True)
class ExtractionResult:
    receipt: ExtractedReceipt
    # The validated output as JSON, already redacted. Safe to persist as audit evidence.
    sanitized_output: dict[str, Any]
    metadata: ModelCallMetadata
    prompt_version: str


class ReceiptExtractor:
    def __init__(
        self,
        provider: ReceiptExtractionProvider,
        prompt: ExtractionPrompt = RECEIPT_EXTRACTION_PROMPT,
    ) -> None:
        self._provider = provider
        self._prompt = prompt

    @property
    def provider(self) -> ReceiptExtractionProvider:
        return self._provider

    def extract(self, document: ReceiptDocument) -> ExtractionResult:
        output = self._provider.extract_receipt(document, self._prompt)
        try:
            validated = ReceiptExtractionOutput.model_validate_json(output.raw_json)
        except ValidationError as exc:
            # Report where validation failed, never the offending values: they are model output
            # derived from receipt contents. `from None` because the ValidationError's own
            # message embeds those values and would reach logs through the traceback.
            fields = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})
            raise AIOutputInvalid(
                "Model output failed schema validation.",
                details={"error_count": exc.error_count(), "fields": fields[:20]},
            ) from None
        return ExtractionResult(
            receipt=validated.to_domain(),
            sanitized_output=validated.model_dump(mode="json"),
            metadata=output.metadata,
            prompt_version=self._prompt.version,
        )
