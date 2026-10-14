"""OllamaReceiptProvider with a mocked HTTP transport, and the PDF rasterizer.
No Ollama server or model is needed."""

import base64
import io
import json
from collections.abc import Callable
from typing import Any

import httpx2
import pypdfium2 as pdfium
import pytest
from PIL import Image

from app.ai.prompts.expense_categorization import (
    CategorizationInput,
    build_categorization_prompt,
)
from app.ai.prompts.receipt_extraction import RECEIPT_EXTRACTION_PROMPT
from app.ai.providers.base import ReceiptDocument
from app.ai.providers.factory import build_ai_provider
from app.ai.providers.ollama import OllamaReceiptProvider
from app.ai.providers.rasterize import MAX_HEIGHT, MAX_WIDTH, pdf_to_png
from app.config import Settings
from app.domain.errors import (
    AIOutputInvalid,
    AIProviderError,
    AIProviderUnavailable,
    ReceiptNotProcessable,
)
from app.domain.expenses.categories import CategoryOption
from app.domain.receipts.file_types import ReceiptFileType
from evals.synthetic_pdf import render_receipt_pdf
from tests.fixtures import receipt_files
from tests.fixtures.ai import valid_output

MODEL = "qwen2.5vl:7b"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
RECEIPT_PDF = render_receipt_pdf(["ACME BISTRO", "TOTAL 48.27"])
Handler = Callable[[httpx2.Request], httpx2.Response]


def _chat_response(content: str | None, done_reason: str = "stop") -> dict[str, Any]:
    return {
        "model": MODEL,
        "message": {"role": "assistant", "content": content},
        "done": True,
        "done_reason": done_reason,
        "prompt_eval_count": 1800,
        "eval_count": 240,
    }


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


def _provider(handler: Handler) -> tuple[OllamaReceiptProvider, _Recorder]:
    recorder = _Recorder(handler)
    client = httpx2.Client(base_url="http://ollama.test", transport=httpx2.MockTransport(recorder))
    ticks = iter([5.0, 9.5])
    return OllamaReceiptProvider(client, MODEL, 2048, clock=lambda: next(ticks)), recorder


def _ok(content: str) -> Handler:
    return lambda request: httpx2.Response(200, json=_chat_response(content))


def _pdf(pages: int) -> bytes:
    document = pdfium.PdfDocument.new()
    for _ in range(pages):
        document.new_page(300, 400)
    buffer = io.BytesIO()
    document.save(buffer)
    document.close()
    return buffer.getvalue()


class TestRequest:
    def test_sends_schema_constrained_deterministic_chat(self) -> None:
        provider, recorder = _provider(_ok(json.dumps(valid_output())))
        provider.extract_receipt(
            ReceiptDocument(receipt_files.png(), ReceiptFileType.PNG), RECEIPT_EXTRACTION_PROMPT
        )

        request = recorder.requests[-1]
        assert (request.method, request.url.path) == ("POST", "/api/chat")
        body = recorder.body
        assert body["model"] == MODEL
        assert body["stream"] is False
        assert body["format"] == RECEIPT_EXTRACTION_PROMPT.output_schema
        assert body["options"]["temperature"] == 0
        assert body["options"]["num_predict"] == 2048
        system, user = body["messages"]
        assert system == {"role": "system", "content": RECEIPT_EXTRACTION_PROMPT.system}
        # Receipt content travels only as an image, never inside prompt text.
        assert user["content"] == RECEIPT_EXTRACTION_PROMPT.instruction
        assert base64.b64decode(user["images"][0]) == receipt_files.png()

    def test_pdf_is_rendered_to_png_before_sending(self) -> None:
        provider, recorder = _provider(_ok(json.dumps(valid_output())))
        provider.extract_receipt(
            ReceiptDocument(RECEIPT_PDF, ReceiptFileType.PDF), RECEIPT_EXTRACTION_PROMPT
        )
        [image] = recorder.body["messages"][1]["images"]
        assert base64.b64decode(image).startswith(PNG_SIGNATURE)

    def test_multi_page_pdf_fails_without_calling_the_model(self) -> None:
        provider, recorder = _provider(_ok("{}"))
        with pytest.raises(ReceiptNotProcessable) as excinfo:
            provider.extract_receipt(
                ReceiptDocument(_pdf(2), ReceiptFileType.PDF), RECEIPT_EXTRACTION_PROMPT
            )
        assert excinfo.value.details == {"pages": 2, "max_pages": 1}
        assert recorder.requests == []


class TestResponse:
    def test_returns_raw_text_and_metadata(self) -> None:
        raw = json.dumps(valid_output())
        provider, _ = _provider(_ok(raw))
        output = provider.extract_receipt(
            ReceiptDocument(receipt_files.jpeg(), ReceiptFileType.JPEG), RECEIPT_EXTRACTION_PROMPT
        )
        assert output.raw_json == raw
        meta = output.metadata
        assert (meta.provider, meta.model, meta.latency_ms) == ("ollama", MODEL, 4500)
        assert (meta.input_tokens, meta.output_tokens, meta.request_id) == (1800, 240, None)

    def test_truncated_output_is_invalid(self) -> None:
        provider, _ = _provider(
            lambda r: httpx2.Response(200, json=_chat_response('{"merchant":', "length"))
        )
        with pytest.raises(AIOutputInvalid) as excinfo:
            provider.extract_receipt(
                ReceiptDocument(receipt_files.png(), ReceiptFileType.PNG), RECEIPT_EXTRACTION_PROMPT
            )
        assert excinfo.value.details == {"stop_reason": "length"}

    @pytest.mark.parametrize(
        "payload", [{"done_reason": "stop"}, _chat_response(""), _chat_response(None)]
    )
    def test_missing_or_empty_content_is_invalid(self, payload: dict[str, Any]) -> None:
        provider, _ = _provider(lambda r: httpx2.Response(200, json=payload))
        with pytest.raises(AIOutputInvalid):
            provider.extract_receipt(
                ReceiptDocument(receipt_files.png(), ReceiptFileType.PNG), RECEIPT_EXTRACTION_PROMPT
            )

    def test_non_json_body_is_invalid(self) -> None:
        provider, _ = _provider(lambda r: httpx2.Response(200, text="<html>proxy</html>"))
        with pytest.raises(AIOutputInvalid):
            provider.extract_receipt(
                ReceiptDocument(receipt_files.png(), ReceiptFileType.PNG), RECEIPT_EXTRACTION_PROMPT
            )


class TestErrors:
    @pytest.mark.parametrize("status", [408, 429, 500, 503])
    def test_transient_statuses_are_retryable(self, status: int) -> None:
        provider, _ = _provider(lambda r: httpx2.Response(status, json={"error": "busy"}))
        with pytest.raises(AIProviderUnavailable) as excinfo:
            provider.extract_receipt(
                ReceiptDocument(receipt_files.png(), ReceiptFileType.PNG), RECEIPT_EXTRACTION_PROMPT
            )
        assert excinfo.value.details == {"status_code": status}

    @pytest.mark.parametrize("status", [400, 404])
    def test_model_missing_or_bad_request_is_not_retryable(self, status: int) -> None:
        body = {"error": f"model '{MODEL}' not found"}
        provider, _ = _provider(lambda r: httpx2.Response(status, json=body))
        with pytest.raises(AIProviderError):
            provider.extract_receipt(
                ReceiptDocument(receipt_files.png(), ReceiptFileType.PNG), RECEIPT_EXTRACTION_PROMPT
            )

    @pytest.mark.parametrize(
        "error", [httpx2.ConnectError("refused"), httpx2.ReadTimeout("slow model")]
    )
    def test_unreachable_server_is_retryable(self, error: Exception) -> None:
        def fail(request: httpx2.Request) -> httpx2.Response:
            raise error

        provider, _ = _provider(fail)
        with pytest.raises(AIProviderUnavailable):
            provider.extract_receipt(
                ReceiptDocument(receipt_files.png(), ReceiptFileType.PNG), RECEIPT_EXTRACTION_PROMPT
            )


class TestRasterize:
    def test_renders_single_page_pdf_within_bounds(self) -> None:
        png = pdf_to_png(RECEIPT_PDF)
        image = Image.open(io.BytesIO(png))
        assert image.format == "PNG"
        assert image.width <= MAX_WIDTH and image.height <= MAX_HEIGHT
        # Small receipts are upscaled for legibility (300 pt wide page -> 3x).
        assert image.width == 900

    def test_huge_declared_page_size_is_bounded(self) -> None:
        document = pdfium.PdfDocument.new()
        document.new_page(14_400, 14_400)  # 200 x 200 inches
        buffer = io.BytesIO()
        document.save(buffer)
        image = Image.open(io.BytesIO(pdf_to_png(buffer.getvalue())))
        assert image.width <= MAX_WIDTH and image.height <= MAX_HEIGHT

    @pytest.mark.parametrize("pages", [0, 2, 5])
    def test_rejects_anything_but_one_page(self, pages: int) -> None:
        with pytest.raises(ReceiptNotProcessable):
            pdf_to_png(_pdf(pages))

    def test_unreadable_pdf_is_not_processable(self) -> None:
        # Valid magic bytes, but not a parseable PDF.
        with pytest.raises(ReceiptNotProcessable):
            pdf_to_png(receipt_files.pdf())


class TestSettings:
    DB_URL = "postgresql+psycopg://user:pw@localhost:55432/expense"

    def test_factory_builds_ollama_provider(self) -> None:
        settings = Settings(
            _env_file=None, database_url=self.DB_URL, ai_provider="ollama", ollama_model=MODEL
        )
        provider = build_ai_provider(settings)
        assert isinstance(provider, OllamaReceiptProvider)
        assert (provider.name, provider.model) == ("ollama", MODEL)

    def test_ollama_allowed_in_production(self) -> None:
        Settings(
            _env_file=None,
            database_url=self.DB_URL,
            app_env="production",
            ai_provider="ollama",
            export_adapter="none",
            public_base_url="https://expenses.example.com",
        )

    def test_lease_must_outlive_ollama_timeout(self) -> None:
        with pytest.raises(ValueError, match="OLLAMA_TIMEOUT_SECONDS"):
            Settings(
                _env_file=None,
                database_url=self.DB_URL,
                ai_provider="ollama",
                ollama_timeout_seconds=600,
                extraction_lease_seconds=600,
            )


class TestCategorization:
    PROMPT = build_categorization_prompt(
        CategorizationInput(
            merchant="Acme Bistro",
            line_item_descriptions=(),
            categories=(CategoryOption("MEALS", "Meals", None),),
        )
    )

    def test_sends_text_only_schema_constrained_chat(self) -> None:
        raw = json.dumps({"category_code": None, "confidence": None, "rationale": None})
        provider, recorder = _provider(_ok(raw))

        output = provider.categorize_expense(self.PROMPT)

        assert output.raw_json == raw
        body = recorder.body
        assert body["format"] == self.PROMPT.output_schema
        assert body["options"]["temperature"] == 0
        system, user = body["messages"]
        assert system == {"role": "system", "content": self.PROMPT.system}
        assert user == {"role": "user", "content": self.PROMPT.user_text}

    def test_truncated_output_is_invalid(self) -> None:
        handler: Handler = lambda request: httpx2.Response(  # noqa: E731
            200, json=_chat_response('{"category', done_reason="length")
        )
        provider, _ = _provider(handler)
        with pytest.raises(AIOutputInvalid):
            provider.categorize_expense(self.PROMPT)
