import anthropic

from app.ai.providers.base import ReceiptExtractionProvider
from app.ai.providers.claude import ClaudeReceiptProvider
from app.ai.providers.mock import MockReceiptProvider
from app.ai.providers.ollama import OllamaReceiptProvider
from app.config import Settings


def build_receipt_extraction_provider(settings: Settings) -> ReceiptExtractionProvider:
    """Called by the worker only. The API process never builds a provider, so it doesn't need
    the provider credential (least privilege)."""
    if settings.ai_provider == "mock":
        return MockReceiptProvider()
    if settings.ai_provider == "ollama":
        return OllamaReceiptProvider.connect(
            settings.ollama_base_url,
            settings.ollama_model,
            settings.ollama_max_tokens,
            settings.ollama_timeout_seconds,
        )
    if settings.anthropic_api_key is None:
        raise ValueError("ANTHROPIC_API_KEY is required when AI_PROVIDER=anthropic.")
    client = anthropic.Anthropic(
        api_key=settings.anthropic_api_key.get_secret_value(),
        timeout=settings.anthropic_timeout_seconds,
        max_retries=settings.anthropic_max_retries,
    )
    return ClaudeReceiptProvider(client, settings.anthropic_model, settings.anthropic_max_tokens)
