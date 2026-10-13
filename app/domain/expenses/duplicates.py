"""Deterministic duplicate detection (FR-005, DESIGN §2 Step 5, ADR-014).

A candidate is an earlier draft in the same organization. Matching combines several signals
and never relies on model judgment. Strength:
- DEFINITIVE: the same receipt file (SHA-256).
- HIGH: the same receipt number at the same merchant, or the same employee, merchant, amount
  and date.
- MEDIUM: the same merchant and amount within a few days, by anyone in the organization
  (for example, two people each claiming a shared bill).

Merchants match on the normalized key (no fuzzy matching), amounts on exact value and
currency.
"""

import re
import unicodedata
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from app.domain.expenses.categories import normalize_merchant
from app.domain.money import Money


class DuplicateSignal(StrEnum):
    SAME_RECEIPT_FILE = "SAME_RECEIPT_FILE"
    SAME_RECEIPT_NUMBER = "SAME_RECEIPT_NUMBER"
    SAME_EMPLOYEE = "SAME_EMPLOYEE"
    SAME_MERCHANT = "SAME_MERCHANT"
    SAME_AMOUNT = "SAME_AMOUNT"
    SAME_DATE = "SAME_DATE"
    NEAR_DATE = "NEAR_DATE"


class DuplicateStrength(StrEnum):
    DEFINITIVE = "DEFINITIVE"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"


_RANK = {DuplicateStrength.DEFINITIVE: 0, DuplicateStrength.HIGH: 1, DuplicateStrength.MEDIUM: 2}


@dataclass(frozen=True)
class DuplicateDetectionConfig:
    version: str
    # Two dates at most this many days apart count as NEAR_DATE (inclusive).
    near_date_window_days: int
    max_findings: int


DEFAULT_DUPLICATE_DETECTION = DuplicateDetectionConfig(
    version="duplicate-detection-v1",
    near_date_window_days=3,
    max_findings=10,
)


@dataclass(frozen=True)
class DuplicateEvidence:
    """What duplicate matching looks at for one draft: its current values plus the receipt's
    hash and the extracted receipt number."""

    draft_id: uuid.UUID
    employee_user_id: uuid.UUID
    merchant: str | None
    transaction_date: date | None
    amount: Money | None
    receipt_sha256: str
    receipt_number: str | None


@dataclass(frozen=True)
class DuplicateMatch:
    candidate_draft_id: uuid.UUID
    strength: DuplicateStrength
    signals: tuple[DuplicateSignal, ...]
    day_difference: int | None


def normalize_receipt_number(value: str | None) -> str | None:
    """ "INV-0042", "inv 0042" and "INV0042" are the same number."""
    if value is None:
        return None
    folded = unicodedata.normalize("NFKC", value).casefold()
    key = "".join(re.findall(r"[^\W_]+", folded))
    return key or None


def _signals(
    subject: DuplicateEvidence, candidate: DuplicateEvidence, config: DuplicateDetectionConfig
) -> tuple[set[DuplicateSignal], int | None]:
    signals: set[DuplicateSignal] = set()
    if subject.receipt_sha256 == candidate.receipt_sha256:
        signals.add(DuplicateSignal.SAME_RECEIPT_FILE)
    number = normalize_receipt_number(subject.receipt_number)
    if number is not None and number == normalize_receipt_number(candidate.receipt_number):
        signals.add(DuplicateSignal.SAME_RECEIPT_NUMBER)
    if subject.employee_user_id == candidate.employee_user_id:
        signals.add(DuplicateSignal.SAME_EMPLOYEE)
    merchant = normalize_merchant(subject.merchant) if subject.merchant else ""
    if merchant and candidate.merchant and merchant == normalize_merchant(candidate.merchant):
        signals.add(DuplicateSignal.SAME_MERCHANT)
    if (
        subject.amount is not None
        and candidate.amount is not None
        and subject.amount.currency == candidate.amount.currency
        and subject.amount.amount == candidate.amount.amount
    ):
        signals.add(DuplicateSignal.SAME_AMOUNT)
    days: int | None = None
    if subject.transaction_date is not None and candidate.transaction_date is not None:
        days = abs((subject.transaction_date - candidate.transaction_date).days)
        if days == 0:
            signals.add(DuplicateSignal.SAME_DATE)
        elif days <= config.near_date_window_days:
            signals.add(DuplicateSignal.NEAR_DATE)
    return signals, days


def _strength(signals: set[DuplicateSignal]) -> DuplicateStrength | None:
    s = DuplicateSignal
    if s.SAME_RECEIPT_FILE in signals:
        return DuplicateStrength.DEFINITIVE
    if {s.SAME_RECEIPT_NUMBER, s.SAME_MERCHANT} <= signals:
        return DuplicateStrength.HIGH
    if {s.SAME_EMPLOYEE, s.SAME_MERCHANT, s.SAME_AMOUNT, s.SAME_DATE} <= signals:
        return DuplicateStrength.HIGH
    if {s.SAME_MERCHANT, s.SAME_AMOUNT} <= signals and (
        s.SAME_DATE in signals or s.NEAR_DATE in signals
    ):
        return DuplicateStrength.MEDIUM
    return None


def find_duplicates(
    subject: DuplicateEvidence,
    candidates: Sequence[DuplicateEvidence],
    config: DuplicateDetectionConfig,
) -> tuple[DuplicateMatch, ...]:
    """Strongest matches first, at most `config.max_findings`. Candidates keep their given
    order within one strength (callers pass the most recent first)."""
    matches: list[DuplicateMatch] = []
    for candidate in candidates:
        if candidate.draft_id == subject.draft_id:
            continue
        signals, days = _signals(subject, candidate, config)
        strength = _strength(signals)
        if strength is None:
            continue
        ordered = tuple(signal for signal in DuplicateSignal if signal in signals)
        matches.append(DuplicateMatch(candidate.draft_id, strength, ordered, days))
    matches.sort(key=lambda match: _RANK[match.strength])
    return tuple(matches[: config.max_findings])
