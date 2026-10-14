"""Canonical approved reports for adapter tests (ADR-019): one line by default, more on
request. Keyword arguments naming an expense field apply to the default line."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from app.domain.expenses.exports import export_idempotency_key
from app.domain.money import Money
from app.integrations.accounting.base import ApprovedExpenseClaim, ApprovedExpenseLine

_LINE_FIELDS = set(ApprovedExpenseLine.__dataclass_fields__) - {"draft_id"}


def line(**overrides: Any) -> ApprovedExpenseLine:
    values: dict[str, Any] = {
        "draft_id": uuid.uuid4(),
        "merchant": "Acme Bistro",
        "transaction_date": date(2026, 10, 10),
        "amount": Money(Decimal("48.27"), "USD"),
        "category_code": "MEALS",
        "category_name": "Meals",
        "category_external_mapping": {},
        "business_purpose": "Client lunch",
        "project_code": None,
        "client_name": None,
        "receipt_id": uuid.uuid4(),
        "receipt_sha256": "ab" * 32,
    }
    values.update(overrides)
    return ApprovedExpenseLine(**values)


def approved_claim(
    claim_id: uuid.UUID | None = None,
    *,
    lines: list[ApprovedExpenseLine] | None = None,
    mapping: dict[str, Any] | None = None,
    **overrides: Any,
) -> ApprovedExpenseClaim:
    claim_id = claim_id or uuid.uuid4()
    line_overrides = {k: overrides.pop(k) for k in list(overrides) if k in _LINE_FIELDS}
    if mapping is not None:
        line_overrides.setdefault("category_external_mapping", mapping)
    lines = lines or [line(**line_overrides)]
    currency = lines[0].amount.currency
    values: dict[str, Any] = {
        "claim_id": claim_id,
        "organization_id": uuid.uuid4(),
        "idempotency_key": export_idempotency_key(claim_id),
        "employee_user_id": uuid.uuid4(),
        "title": "Client visit",
        "total": Money(sum((ln.amount.amount for ln in lines), Decimal(0)), currency),
        "approved_at": datetime(2026, 10, 13, 15, 0, tzinfo=UTC),
        "lines": tuple(lines),
    }
    values.update(overrides)
    return ApprovedExpenseClaim(**values)
