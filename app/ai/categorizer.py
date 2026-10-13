"""Expense categorization at the AI boundary: provider call -> strict validation -> result.

The model may only choose among the categories it was offered. Output naming any other code is
rejected as AIOutputInvalid, exactly like output that fails the schema (ADR-013).
"""

from dataclasses import dataclass

from pydantic import ValidationError

from app.ai.prompts.expense_categorization import (
    CategorizationInput,
    build_categorization_prompt,
)
from app.ai.providers.base import ExpenseCategorizationProvider, ModelCallMetadata
from app.ai.schemas import CategorizationOutput
from app.domain.errors import AIOutputInvalid


@dataclass(frozen=True)
class CategorizationResult:
    # None when the model found no fitting category.
    category_code: str | None
    confidence: float | None
    rationale: str | None
    metadata: ModelCallMetadata
    prompt_version: str


class ExpenseCategorizer:
    def __init__(self, provider: ExpenseCategorizationProvider) -> None:
        self._provider = provider

    @property
    def provider(self) -> ExpenseCategorizationProvider:
        return self._provider

    def categorize(self, data: CategorizationInput) -> CategorizationResult:
        if not data.categories:
            raise ValueError("Categorization needs at least one category.")
        prompt = build_categorization_prompt(data)
        output = self._provider.categorize_expense(prompt)
        try:
            validated = CategorizationOutput.model_validate_json(output.raw_json)
        except ValidationError as exc:
            # Field paths only, never values: see ReceiptExtractor.
            fields = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})
            raise AIOutputInvalid(
                "Model output failed schema validation.",
                details={"error_count": exc.error_count(), "fields": fields[:20]},
            ) from None

        allowed = {option.code for option in data.categories}
        if validated.category_code is not None and validated.category_code not in allowed:
            # The model must not invent categories (DESIGN.md §2 Step 4).
            raise AIOutputInvalid(
                "Model chose a category that was not offered.",
                details={"fields": ["category_code"]},
            )
        # A confidence without a category is meaningless; drop it rather than store it.
        confidence = validated.confidence if validated.category_code is not None else None
        return CategorizationResult(
            category_code=validated.category_code,
            confidence=confidence,
            rationale=validated.rationale,
            metadata=output.metadata,
            prompt_version=prompt.version,
        )
