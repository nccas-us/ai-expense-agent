import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from app.config import Settings
from app.domain.expenses.exports import export_idempotency_key
from app.domain.money import Money
from app.integrations.accounting.base import ApprovedExpenseClaim
from app.integrations.accounting.factory import build_export_adapter
from app.integrations.accounting.mock import MockExportAdapter


def claim(claim_id: uuid.UUID) -> ApprovedExpenseClaim:
    return ApprovedExpenseClaim(
        claim_id=claim_id,
        organization_id=uuid.uuid4(),
        idempotency_key=export_idempotency_key(claim_id),
        employee_user_id=uuid.uuid4(),
        merchant="Acme Bistro",
        transaction_date=date(2026, 10, 10),
        amount=Money(Decimal("48.27"), "USD"),
        category_code="MEALS",
        category_name="Meals",
        category_external_mapping={},
        business_purpose="Client lunch",
        project_code=None,
        client_name=None,
        receipt_id=uuid.uuid4(),
        receipt_sha256="0" * 64,
        approved_at=datetime(2026, 10, 13, tzinfo=UTC),
    )


def test_idempotency_key_is_stable_per_claim() -> None:
    claim_id = uuid.uuid4()
    assert export_idempotency_key(claim_id) == export_idempotency_key(claim_id)
    assert export_idempotency_key(claim_id) == f"expense-claim:{claim_id}"
    assert export_idempotency_key(claim_id) != export_idempotency_key(uuid.uuid4())


def test_mock_reference_depends_only_on_the_key() -> None:
    claim_id = uuid.uuid4()
    adapter = MockExportAdapter()
    first = adapter.export_claim(claim(claim_id)).external_reference
    assert first == adapter.export_claim(claim(claim_id)).external_reference
    assert first != adapter.export_claim(claim(uuid.uuid4())).external_reference
    assert first.startswith("MOCK-")


def test_factory() -> None:
    settings = Settings(_env_file=None, database_url="postgresql+psycopg://u:p@h/db")
    assert build_export_adapter(settings).name == "mock"
    with pytest.raises(ValueError, match="No export adapter"):
        build_export_adapter(settings.model_copy(update={"export_adapter": "none"}))
