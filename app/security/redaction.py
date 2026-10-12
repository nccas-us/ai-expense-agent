"""Deterministic redaction of payment-card data in model output (SECURITY.md §5).

Applied at the AI boundary, before extracted text is persisted or returned, so an unmasked
card number never reaches the database, logs or API responses.
"""

import re

# A digit run of 5+ digits, allowing single spaces or dashes between digits ("4111 1111-1111").
_DIGIT_RUN = re.compile(r"\d(?:[ -]?\d){4,}")
# PAN-like runs (13-19 digits) inside free text such as merchant names or line items.
_PAN_LIKE = re.compile(r"\d(?:[ -]?\d){12,18}")
_KEEP_LAST = 4


def _mask(match: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", match.group())
    return "****" + digits[-_KEEP_LAST:]


def redact_payment_hint(hint: str) -> str:
    """Keep the card brand/words and at most the last four digits of any number:
    "Visa 4111 1111 1111 1234" -> "Visa ****1234". Short numbers (<= 4 digits) are kept."""
    return _DIGIT_RUN.sub(_mask, hint)


def redact_card_numbers(text: str) -> str:
    """Mask card-number-length digit runs in free text, leaving ordinary numbers alone."""
    return _PAN_LIKE.sub(_mask, text)
