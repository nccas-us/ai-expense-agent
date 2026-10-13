"""Accounting/ERP export port (FR-011, DESIGN §11, ADR-016).

The adapter receives a canonical, vendor-neutral view of an approved claim and maps it to its
target. Vendor-specific fields never enter the domain: per-category account mappings live in
`expense_categories.external_mapping_json` and are passed through untouched.
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Protocol

from app.domain.money import Money


@dataclass(frozen=True)
class ApprovedExpenseClaim:
    claim_id: uuid.UUID
    organization_id: uuid.UUID
    # Send with every attempt; the target must treat a repeat as the same entry.
    idempotency_key: str
    employee_user_id: uuid.UUID
    merchant: str
    transaction_date: date
    amount: Money
    category_code: str
    category_name: str
    # Opaque to the application; the adapter interprets its own keys (e.g. an account code).
    category_external_mapping: Mapping[str, Any]
    business_purpose: str
    project_code: str | None
    client_name: str | None
    receipt_id: uuid.UUID
    receipt_sha256: str
    approved_at: datetime


@dataclass(frozen=True)
class ExportResult:
    # The target's ID for the entry; stored and shown to finance. Must not be a secret.
    external_reference: str


class ExportUnavailable(Exception):
    """Transient: worth retrying. `code` is stable and safe to store."""

    def __init__(self, code: str = "EXPORT_UNAVAILABLE") -> None:
        super().__init__(code)
        self.code = code


class ExportRejected(Exception):
    """The target refused this claim; retrying won't help until something changes."""

    def __init__(self, code: str = "EXPORT_REJECTED") -> None:
        super().__init__(code)
        self.code = code


class ExpenseExportAdapter(Protocol):
    @property
    def name(self) -> str: ...

    def export_claim(self, claim: ApprovedExpenseClaim) -> ExportResult: ...
