"""ClaudeReceiptProvider against the real Anthropic SDK with a mocked HTTP transport.
No network access and no API key are used."""

import base64
import json
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2
import pytest

from app.ai.prompts.expense_categorization import (
    CategorizationInput,
    build_categorization_prompt,
)
from app.ai.prompts.receipt_extraction import RECEIPT_EXTRACTION_PROMPT
from app.ai.providers.base import ReceiptDocument
from app.ai.providers.claude import MAX_IMAGE_BASE64_BYTES, ClaudeReceiptProvider
from app.ai.providers.factory import build_ai_provider
from app.ai.providers.mock import MockReceiptProvider
from app.config import Settings
from app.domain.errors import (
    AIOutputInvalid,
    AIProviderError,
    AIProviderUnavailable,
    ReceiptNotProcessable,
)
from app.domain.expenses.categories import CategoryOption
from app.domain.receipts.file_types import ReceiptFileType
from tests.fixtures import receipt_files
from tests.fixtures.ai import valid_output

MODEL = "claude-test-model"
PDF = ReceiptDocument(content=receipt_files.pdf(), media_type=ReceiptFileType.PDF)
PNG = ReceiptDocument(content=receipt_files.png(), media_type=ReceiptFileType.PNG)

Handler = Callable[[httpx2.Request], httpx2.Response]


def _message(
    text: str | None = None, stop_reason: str = "end_turn", **overrides: Any
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": MODEL,
        "content": [] if text is None else [{"type": "text", "text": text}],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 1500, "output_tokens": 250},
    }
    body.update(overrides)
    return body


def _respond(body: dict[str, Any], status: int = 200) -> Handler:
    return lambda request: httpx2.Response(status, json=body, headers={"request-id": "req_abc"})


class _Recorder:
    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.handler(request)

    @property
    def body(self) -> dict[str, Any]:
        parsed: dict[str, Any] = json.loads(self.requests[-1].content)
        return parsed


def _provider(handler: Handler) -> tuple[ClaudeReceiptProvider, _Recorder]:
    recorder = _Recorder(handler)
    client = anthropic.Anthropic(
        api_key="test-key",
        max_retries=0,
        http_client=httpx2.Client(transport=httpx2.MockTransport(recorder)),
    )
    ticks = iter([10.0, 10.25])
    return ClaudeReceiptProvider(client, MODEL, 1024, clock=lambda: next(ticks)), recorder


def test_returns_raw_text_and_call_metadata() -> None:
    raw = json.dumps(valid_output())
    provider, _ = _provider(_respond(_message(raw)))

    output = provider.extract_receipt(PDF, RECEIPT_EXTRACTION_PROMPT)

    assert output.raw_json == raw
    meta = output.metadata
    assert (meta.provider, meta.model, meta.latency_ms) == ("anthropic", MODEL, 250)
    assert (meta.input_tokens, meta.output_tokens, meta.request_id) == (1500, 250, "req_abc")


def test_request_sends_only_document_prompt_and_schema() -> None:
    provider, recorder = _provider(_respond(_message(json.dumps(valid_output()))))
    provider.extract_receipt(PDF, RECEIPT_EXTRACTION_PROMPT)

    body = recorder.body
    assert set(body) == {"model", "max_tokens", "system", "messages", "output_config"}
    assert body["model"] == MODEL
    assert body["system"] == RECEIPT_EXTRACTION_PROMPT.system
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert body["output_config"]["format"]["schema"] == anthropic.transform_schema(
        RECEIPT_EXTRACTION_PROMPT.output_schema
    )
    [message] = body["messages"]
    document, instruction = message["content"]
    assert document == {
        "type": "document",
        "source": {
            "type": "base64",
            "media_type": "application/pdf",
            "data": base64.standard_b64encode(PDF.content).decode(),
        },
    }
    # Receipt content is a document block, never interpolated into the prompt text.
    assert instruction == {"type": "text", "text": RECEIPT_EXTRACTION_PROMPT.instruction}
    assert recorder.requests[-1].headers["x-api-key"] == "test-key"


def test_images_are_sent_as_image_blocks() -> None:
    provider, recorder = _provider(_respond(_message(json.dumps(valid_output()))))
    provider.extract_receipt(PNG, RECEIPT_EXTRACTION_PROMPT)
    block = recorder.body["messages"][0]["content"][0]
    assert block["type"] == "image"
    assert block["source"]["media_type"] == "image/png"


def test_oversized_image_fails_without_calling_the_api() -> None:
    provider, recorder = _provider(_respond(_message("{}")))
    raw_limit = MAX_IMAGE_BASE64_BYTES // 4 * 3
    big = ReceiptDocument(
        content=receipt_files.jpeg("x" * raw_limit), media_type=ReceiptFileType.JPEG
    )
    with pytest.raises(ReceiptNotProcessable):
        provider.extract_receipt(big, RECEIPT_EXTRACTION_PROMPT)
    assert recorder.requests == []


@pytest.mark.parametrize("stop_reason", ["max_tokens", "refusal", "tool_use"])
def test_incomplete_responses_are_invalid_output(stop_reason: str) -> None:
    provider, _ = _provider(_respond(_message('{"merchant":', stop_reason=stop_reason)))
    with pytest.raises(AIOutputInvalid) as excinfo:
        provider.extract_receipt(PDF, RECEIPT_EXTRACTION_PROMPT)
    assert excinfo.value.details == {"stop_reason": stop_reason}


def test_empty_content_is_invalid_output() -> None:
    provider, _ = _provider(_respond(_message(None)))
    with pytest.raises(AIOutputInvalid):
        provider.extract_receipt(PDF, RECEIPT_EXTRACTION_PROMPT)


_ERROR_BODY = {"type": "error", "error": {"type": "api_error", "message": "boom"}}


@pytest.mark.parametrize("status", [408, 409, 429, 500, 503, 504, 529])
def test_transient_statuses_are_retryable(status: int) -> None:
    provider, _ = _provider(_respond(_ERROR_BODY, status))
    with pytest.raises(AIProviderUnavailable) as excinfo:
        provider.extract_receipt(PDF, RECEIPT_EXTRACTION_PROMPT)
    assert excinfo.value.details == {"status_code": status}


@pytest.mark.parametrize("status", [400, 401, 403, 404, 413, 422])
def test_client_errors_are_not_retryable(status: int) -> None:
    provider, _ = _provider(_respond(_ERROR_BODY, status))
    with pytest.raises(AIProviderError) as excinfo:
        provider.extract_receipt(PDF, RECEIPT_EXTRACTION_PROMPT)
    assert excinfo.value.details == {"status_code": status}


@pytest.mark.parametrize("error", [httpx2.ConnectError("refused"), httpx2.ReadTimeout("slow")])
def test_network_failures_are_retryable(error: Exception) -> None:
    def fail(request: httpx2.Request) -> httpx2.Response:
        raise error

    provider, _ = _provider(fail)
    with pytest.raises(AIProviderUnavailable):
        provider.extract_receipt(PDF, RECEIPT_EXTRACTION_PROMPT)


class TestProviderFactory:
    DB_URL = "postgresql+psycopg://user:pw@localhost:55432/expense"

    def test_mock_by_default(self) -> None:
        provider = build_ai_provider(Settings(_env_file=None, database_url=self.DB_URL))
        assert isinstance(provider, MockReceiptProvider)

    def test_anthropic_requires_api_key(self) -> None:
        settings = Settings(_env_file=None, database_url=self.DB_URL, ai_provider="anthropic")
        with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
            build_ai_provider(settings)

    def test_anthropic_with_key_uses_configured_model(self) -> None:
        settings = Settings(
            _env_file=None,
            database_url=self.DB_URL,
            ai_provider="anthropic",
            anthropic_api_key="sk-test",
            anthropic_model=MODEL,
        )
        provider = build_ai_provider(settings)
        assert isinstance(provider, ClaudeReceiptProvider)
        assert (provider.name, provider.model) == ("anthropic", MODEL)


class TestCategorization:
    PROMPT = build_categorization_prompt(
        CategorizationInput(
            merchant="Acme Bistro",
            line_item_descriptions=("Pasta",),
            categories=(CategoryOption("MEALS", "Meals", None),),
        )
    )
    RAW = json.dumps({"category_code": "MEALS", "confidence": 0.9, "rationale": "Restaurant."})

    def test_sends_text_only_request_with_per_request_schema(self) -> None:
        provider, recorder = _provider(_respond(_message(self.RAW)))

        output = provider.categorize_expense(self.PROMPT)

        assert output.raw_json == self.RAW
        assert output.metadata.request_id == "req_abc"
        body = recorder.body
        assert set(body) == {"model", "max_tokens", "system", "messages", "output_config"}
        assert body["system"] == self.PROMPT.system
        assert body["output_config"]["format"]["schema"] == anthropic.transform_schema(
            self.PROMPT.output_schema
        )
        [message] = body["messages"]
        assert message["content"] == [{"type": "text", "text": self.PROMPT.user_text}]

    def test_shares_the_extraction_error_contract(self) -> None:
        provider, _ = _provider(_respond(_message(self.RAW, stop_reason="max_tokens")))
        with pytest.raises(AIOutputInvalid):
            provider.categorize_expense(self.PROMPT)
        provider, _ = _provider(_respond({"type": "error"}, status=529))
        with pytest.raises(AIProviderUnavailable):
            provider.categorize_expense(self.PROMPT)
        provider, _ = _provider(_respond({"type": "error"}, status=400))
        with pytest.raises(AIProviderError):
            provider.categorize_expense(self.PROMPT)
