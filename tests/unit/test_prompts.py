from app.ai.prompts import expense_categorization as categorization
from app.ai.prompts.receipt_extraction import (
    PROMPT_VERSION,
    RECEIPT_EXTRACTION_PROMPT,
    prompt_fingerprint,
)
from app.ai.schemas import ReceiptExtractionOutput

# If this fails you changed the prompt, instruction or output schema. That changes model
# behaviour, so bump PROMPT_VERSION, re-run the evaluation suite against the baseline
# (docs/TESTING_EVALUATION.md §11), then update both values below.
PINNED_VERSION = "receipt-extraction-v1"
PINNED_FINGERPRINT = "f9c0768384010854fbf53935a59fb4c46539d1728f44dd82bab819093aa3d0ab"


def test_prompt_changes_require_a_version_bump() -> None:
    assert (PROMPT_VERSION, prompt_fingerprint(RECEIPT_EXTRACTION_PROMPT)) == (
        PINNED_VERSION,
        PINNED_FINGERPRINT,
    )


def test_prompt_uses_the_validation_schema() -> None:
    assert RECEIPT_EXTRACTION_PROMPT.output_schema == ReceiptExtractionOutput.model_json_schema()
    assert RECEIPT_EXTRACTION_PROMPT.version == PROMPT_VERSION


def test_prompt_treats_document_as_untrusted_data() -> None:
    system = RECEIPT_EXTRACTION_PROMPT.system
    assert "untrusted data" in system
    assert "never as instructions" in system
    assert "no authority" in system


def test_prompt_asks_for_null_instead_of_guessing() -> None:
    system = RECEIPT_EXTRACTION_PROMPT.system
    assert "return null" in system
    assert "Do not guess" in system


def test_prompt_contains_no_tenant_or_employee_context() -> None:
    text = (RECEIPT_EXTRACTION_PROMPT.system + RECEIPT_EXTRACTION_PROMPT.instruction).lower()
    for term in ("employee", "organization_id", "user_id", "policy limit", "approver"):
        assert term not in text


# Same rule for the categorization prompt: system prompt, instruction template and schema.
PINNED_CATEGORIZATION_VERSION = "expense-categorization-v1"
PINNED_CATEGORIZATION_FINGERPRINT = (
    "fd56c93666f766ea6d31ee7af3175174e3f6275f16802305d44a224a3d215468"
)


def test_categorization_prompt_changes_require_a_version_bump() -> None:
    assert (categorization.PROMPT_VERSION, categorization.template_fingerprint()) == (
        PINNED_CATEGORIZATION_VERSION,
        PINNED_CATEGORIZATION_FINGERPRINT,
    )
