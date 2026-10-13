"""Local provider via Ollama (ADR-011): receipt extraction and expense categorization.

Runs the model on the worker's own machine: no per-token cost, and receipts never leave it.
Uses Ollama's `/api/chat` with `format` set to the extraction JSON schema (constrained
decoding); the result is still strictly validated by `app.ai.extractor`.

Findings with Ollama 0.40.3 (2026-10-12): `llama3.2-vision:11b` does not load ("unknown model
architecture: 'mllama'"). `qwen2.5vl:7b` loads and reads amounts correctly when asked
plainly, but under schema-constrained decoding it returns null for most amounts (safe: they
land in review). Generic JSON mode with the schema as text was worse: invented keys and comma
decimals failed validation on 12 of 13 evaluation receipts, so constrained decoding stays.

Local vision models take one image per request and no PDFs, so single-page PDFs are rendered
to PNG first (`rasterize.py`) and multi-page PDFs are rejected as not processable.
"""

import base64
import time
from collections.abc import Callable
from typing import Any

import httpx2

from app.ai.providers.base import (
    ClassificationPrompt,
    ExtractionPrompt,
    ModelCallMetadata,
    ProviderOutput,
    ReceiptDocument,
)
from app.ai.providers.rasterize import pdf_to_png
from app.domain.errors import AIOutputInvalid, AIProviderError, AIProviderUnavailable
from app.domain.receipts.file_types import ReceiptFileType

PROVIDER_NAME = "ollama"

# Room for the system prompt, the JSON schema and the image tokens; Ollama's default context
# is small enough that the request would be silently truncated.
_CONTEXT_TOKENS = 8192


class OllamaReceiptProvider:
    def __init__(
        self,
        client: httpx2.Client,
        model: str,
        max_tokens: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._model = model
        self._max_tokens = max_tokens
        self._clock = clock

    @classmethod
    def connect(
        cls, base_url: str, model: str, max_tokens: int, timeout_seconds: float
    ) -> "OllamaReceiptProvider":
        return cls(httpx2.Client(base_url=base_url, timeout=timeout_seconds), model, max_tokens)

    @property
    def name(self) -> str:
        return PROVIDER_NAME

    @property
    def model(self) -> str:
        return self._model

    def extract_receipt(
        self, document: ReceiptDocument, prompt: ExtractionPrompt
    ) -> ProviderOutput:
        if document.media_type is ReceiptFileType.PDF:
            image = pdf_to_png(document.content)
        else:
            image = document.content
        user = {
            "role": "user",
            "content": prompt.instruction,
            "images": [base64.standard_b64encode(image).decode("ascii")],
        }
        return self._chat(prompt.system, user, prompt.output_schema)

    def categorize_expense(self, prompt: ClassificationPrompt) -> ProviderOutput:
        user = {"role": "user", "content": prompt.user_text}
        return self._chat(prompt.system, user, prompt.output_schema)

    def _chat(
        self, system: str, user: dict[str, Any], output_schema: dict[str, Any]
    ) -> ProviderOutput:
        body: dict[str, Any] = {
            "model": self._model,
            "stream": False,
            "messages": [{"role": "system", "content": system}, user],
            "format": output_schema,
            # Deterministic decoding: identical requests should get identical answers.
            "options": {
                "temperature": 0,
                "num_ctx": _CONTEXT_TOKENS,
                "num_predict": self._max_tokens,
            },
        }
        started = self._clock()
        try:
            response = self._client.post("/api/chat", json=body)
        except httpx2.TransportError as exc:  # connection refused, timeouts
            raise AIProviderUnavailable("Ollama could not be reached.") from exc
        latency_ms = round((self._clock() - started) * 1000)

        if response.status_code != 200:
            details = {"status_code": response.status_code}
            if response.status_code >= 500 or response.status_code in (408, 429):
                raise AIProviderUnavailable("Ollama is temporarily unavailable.", details=details)
            # 404 here means the model isn't pulled: a configuration error, not transient.
            raise AIProviderError("Ollama rejected the request.", details=details)

        try:
            payload = response.json()
            text = payload["message"]["content"]
        except (ValueError, KeyError, TypeError) as exc:
            raise AIOutputInvalid("Ollama returned an unexpected response shape.") from exc
        done_reason = payload.get("done_reason")
        if done_reason != "stop":
            # "length": output hit num_predict, so the JSON is truncated.
            raise AIOutputInvalid(
                "Model did not complete the response.", details={"stop_reason": done_reason}
            )
        if not isinstance(text, str) or not text:
            raise AIOutputInvalid("Model returned no structured output.")

        return ProviderOutput(
            raw_json=text,
            metadata=ModelCallMetadata(
                provider=PROVIDER_NAME,
                model=str(payload.get("model") or self._model),
                latency_ms=latency_ms,
                input_tokens=payload.get("prompt_eval_count"),
                output_tokens=payload.get("eval_count"),
                request_id=None,
            ),
        )
