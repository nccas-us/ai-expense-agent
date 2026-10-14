"""Opt-in check of the ERPNext adapter against a real ERPNext. Skipped unless ERPNEXT_LIVE=1.
Credentials come from ERPNEXT_* environment variables or, for the local stack, from
var/erpnext/credentials.json written by docker/erpnext/bootstrap.py. Posts synthetic journal
entries. Prints no secrets.

    docker compose -f docker/erpnext/compose.yml up -d && python docker/erpnext/bootstrap.py
    ERPNEXT_LIVE=1 pytest -m erpnext_live
"""

import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import pytest

from app.domain.money import Money
from app.integrations.accounting.base import ApprovedExpenseClaim
from app.integrations.accounting.erpnext import ERPNextExportAdapter
from tests.fixtures.exports import approved_claim, line

pytestmark = [
    pytest.mark.erpnext_live,
    pytest.mark.skipif(os.environ.get("ERPNEXT_LIVE") != "1", reason="set ERPNEXT_LIVE=1 to run"),
]

CREDENTIALS = Path("var/erpnext/credentials.json")
EXPENSE_ACCOUNT = "Entertainment Expenses - ED"
TRAVEL_ACCOUNT = "Travel Expenses - ED"
# Inside the local site's 2026 fiscal year.
APPROVED_AT = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)


def config() -> dict[str, str]:
    keys = (
        "ERPNEXT_URL",
        "ERPNEXT_API_KEY",
        "ERPNEXT_API_SECRET",
        "ERPNEXT_COMPANY",
        "ERPNEXT_CREDIT_ACCOUNT",
        "ERPNEXT_COST_CENTER",
    )
    values = {key: os.environ[key] for key in keys if os.environ.get(key)}
    if len(values) < len(keys) and CREDENTIALS.exists():
        values = {**json.loads(CREDENTIALS.read_text(encoding="utf-8")), **values}
    missing = [key for key in keys if not values.get(key)]
    if missing:
        pytest.fail(f"Missing {', '.join(missing)} (run docker/erpnext/bootstrap.py).")
    return values


def synthetic_claim() -> ApprovedExpenseClaim:
    """A two-expense report: one entry, a debit per expense, the total credited."""
    return approved_claim(
        title="Client visit (synthetic test)",
        approved_at=APPROVED_AT,
        lines=[
            line(
                merchant="Acme Bistro (synthetic test)",
                amount=Money(Decimal("48.27"), "USD"),
                category_external_mapping={"erpnext": {"expense_account": EXPENSE_ACCOUNT}},
                project_code="P-1",
            ),
            line(
                merchant="Metro Cab (synthetic test)",
                category_code="TRAVEL",
                category_name="Travel",
                amount=Money(Decimal("21.50"), "USD"),
                category_external_mapping={"erpnext": {"expense_account": TRAVEL_ACCOUNT}},
            ),
        ],
    )


def test_export_posts_one_submitted_entry_and_retries_find_it() -> None:
    settings = config()

    def adapter() -> ERPNextExportAdapter:
        return ERPNextExportAdapter.connect(
            settings["ERPNEXT_URL"],
            settings["ERPNEXT_API_KEY"],
            settings["ERPNEXT_API_SECRET"],
            company=settings["ERPNEXT_COMPANY"],
            credit_account=settings["ERPNEXT_CREDIT_ACCOUNT"],
            default_cost_center=settings["ERPNEXT_COST_CENTER"],
            timeout_seconds=60,
        )

    claim = synthetic_claim()
    first = adapter().export_claim(claim)
    again = adapter().export_claim(claim)
    assert again == first

    headers = {
        "Authorization": f"token {settings['ERPNEXT_API_KEY']}:{settings['ERPNEXT_API_SECRET']}"
    }
    with httpx2.Client(base_url=settings["ERPNEXT_URL"], headers=headers, timeout=60) as client:
        entry: dict[str, Any] = client.get(
            f"/api/resource/Journal%20Entry/{first.external_reference}"
        ).json()["data"]
        same_key = client.get(
            "/api/resource/Journal%20Entry",
            params={"filters": json.dumps([["cheque_no", "=", claim.idempotency_key]])},
        ).json()["data"]

    assert entry["docstatus"] == 1  # submitted, not a draft
    assert (entry["company"], entry["posting_date"]) == (
        settings["ERPNEXT_COMPANY"],
        APPROVED_AT.date().isoformat(),
    )
    lines = sorted(
        (row["account"], row["debit_in_account_currency"], row["credit_in_account_currency"])
        for row in entry["accounts"]
    )
    assert lines == sorted(
        [
            (EXPENSE_ACCOUNT, 48.27, 0.0),
            (TRAVEL_ACCOUNT, 21.5, 0.0),
            (settings["ERPNEXT_CREDIT_ACCOUNT"], 0.0, 69.77),
        ]
    )
    assert len(same_key) == 1
