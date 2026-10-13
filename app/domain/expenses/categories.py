"""Expense categories and the deterministic merchant mapping (DESIGN.md §2 Step 4).

Categories are organization configuration. A merchant mapping is an exact match on a
normalized merchant name; it always takes precedence over an AI recommendation.
"""

import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum

# Stable machine code, e.g. MEALS or TRAVEL_AIR. Codes are what the AI may choose from and what
# policy rules (Phase 4) reference, so they are immutable once created.
CATEGORY_CODE_PATTERN = r"^[A-Z][A-Z0-9_]{1,31}$"
_CATEGORY_CODE = re.compile(CATEGORY_CODE_PATTERN)
MERCHANT_KEY_MAX_LENGTH = 200


class CategorySource(StrEnum):
    """Where a draft's category came from. EMPLOYEE always wins: the system never overwrites a
    category the employee chose."""

    MERCHANT_MAPPING = "MERCHANT_MAPPING"
    AI = "AI"
    EMPLOYEE = "EMPLOYEE"


class RecommendationSource(StrEnum):
    MERCHANT_MAPPING = "MERCHANT_MAPPING"
    AI = "AI"


@dataclass(frozen=True)
class CategoryOption:
    """An active category as offered to the AI classifier."""

    code: str
    name: str
    description: str | None


def is_category_code(code: str) -> bool:
    return _CATEGORY_CODE.fullmatch(code) is not None


def normalize_merchant(name: str) -> str:
    """Key for exact merchant matching: compatibility-normalized, case-folded, with runs of
    punctuation and whitespace collapsed to one space. "ACME Bistro, Inc." and "acme  bistro
    inc" share a key; "Acme Bistro #12" does not match "Acme Bistro" (no fuzzy matching)."""
    folded = unicodedata.normalize("NFKC", name).casefold()
    words = re.findall(r"\w+", folded)
    return " ".join(words)[:MERCHANT_KEY_MAX_LENGTH]


@dataclass(frozen=True)
class CategorizationConfig:
    """Versioned rules for applying an AI category recommendation. Lives in code like the
    extraction rules; moves to configuration data with the policy engine (Phase 4)."""

    version: str
    # An AI recommendation at or above this confidence prefills the draft's category; below it,
    # the recommendation is shown but the employee must choose. Uncalibrated.
    min_confidence: float
    # Bounds on what one classification request carries.
    max_categories: int
    max_line_items: int


DEFAULT_CATEGORIZATION = CategorizationConfig(
    version="categorization-v1",
    min_confidence=0.85,
    max_categories=100,
    max_line_items=20,
)
