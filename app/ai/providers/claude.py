"""Anthropic Claude provider: receipt extraction and expense categorization.

Uses structured outputs (`output_config.format` with a JSON schema) so the model is
constrained to the output schema; the result is still validated by `app.ai.extractor` or
`app.ai.categorizer`. An extraction request carries only the receipt and the extraction
prompt; a categorization request only the merchant, line-item descriptions and category list.
Neither carries employee, organization or policy data (SECURITY.md §6). Retries across
attempts belong to the job runner, so SDK errors are translated into retryable /
non-retryable domain errors here.
"""

import base64
import time
from collections.abc import Callable
from typing import Any

import anthropic
from anthropic.types import MessageParam

from app.ai.providers.base import (
    ClassificationPrompt,
    ExtractionPrompt,
    ModelCallMetadata,
    ProviderOutput,
    ReceiptDocument,
)
from app.domain.errors import (
    AIOutputInvalid,
    AIProviderError,
    AIProviderUnavailable,
    ReceiptNotProcessable,
)
from app.domain.receipts.file_types import ReceiptFileType

PROVIDER_NAME = "anthropic"

# The API rejects base64 image payloads over 5 MB. Fail before sending rather than paying for
# a request that can't succeed. PDFs fit within MAX_UPLOAD_BYTES and the 32 MB request limit.
MAX_IMAGE_BASE64_BYTES = 5 * 1024 * 1024

_RETRYABLE_STATUS = frozenset({408, 409, 429})


class ClaudeReceiptProvider:
    def __init__(
        self,
        client: anthropic.Anthropic,
        model: str,
        max_tokens: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._model = model
        self._max_tokens = max_tokens
        self._clock = clock

    @property
    def name(self) -> str:
        return PROVIDER_NAME

    @property
    def model(self) -> str:
        return self._model

    def extract_receipt(
        self, document: ReceiptDocument, prompt: ExtractionPrompt
    ) -> ProviderOutput:
        content: list[Any] = [
            _document_block(document),
            {"type": "text", "text": prompt.instruction},
        ]
        return self._structured_call(prompt.system, content, prompt.output_schema)

    def categorize_expense(self, prompt: ClassificationPrompt) -> ProviderOutput:
        content: list[Any] = [{"type": "text", "text": prompt.user_text}]
        return self._structured_call(prompt.system, content, prompt.output_schema)

    def _structured_call(
        self, system: str, content: list[Any], output_schema: dict[str, Any]
    ) -> ProviderOutput:
        messages: list[MessageParam] = [{"role": "user", "content": content}]
        started = self._clock()
        try:
            message = self._client.messages.create(
                model=self._model,
                max_tokens=self._max_tokens,
                system=system,
                messages=messages,
                output_config={
                    "format": {
                        "type": "json_schema",
                        "schema": anthropic.transform_schema(output_schema),
                    }
                },
            )
        except anthropic.APIConnectionError as exc:  # includes timeouts
            raise AIProviderUnavailable("AI provider could not be reached.") from exc
        except anthropic.APIStatusError as exc:
            details = {"status_code": exc.status_code}
            if exc.status_code >= 500 or exc.status_code in _RETRYABLE_STATUS:
                raise AIProviderUnavailable(
                    "AI provider is temporarily unavailable.", details=details
                ) from exc
            raise AIProviderError("AI provider rejected the request.", details=details) from exc
        latency_ms = round((self._clock() - started) * 1000)

        if message.stop_reason != "end_turn":
            # max_tokens: truncated JSON; refusal: no answer. Both are unusable output.
            raise AIOutputInvalid(
                "Model did not complete the response.",
                details={"stop_reason": message.stop_reason},
            )
        text = "".join(block.text for block in message.content if block.type == "text")
        if not text:
            raise AIOutputInvalid("Model returned no structured output.")

        return ProviderOutput(
            raw_json=text,
            metadata=ModelCallMetadata(
                provider=PROVIDER_NAME,
                model=message.model,
                latency_ms=latency_ms,
                input_tokens=message.usage.input_tokens,
                output_tokens=message.usage.output_tokens,
                request_id=message._request_id,
            ),
        )


def _document_block(document: ReceiptDocument) -> Any:
    data = base64.standard_b64encode(document.content).decode("ascii")
    if document.media_type is ReceiptFileType.PDF:
        return {
            "type": "document",
            "source": {"type": "base64", "media_type": "application/pdf", "data": data},
        }
    if len(data) > MAX_IMAGE_BASE64_BYTES:
        raise ReceiptNotProcessable(
            "Receipt image is too large for the extraction provider.",
            details={"max_base64_bytes": MAX_IMAGE_BASE64_BYTES},
        )
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": document.media_type.value, "data": data},
    }
