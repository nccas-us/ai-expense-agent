"""Opt-in check of the QuickBooks adapter against a real sandbox company. Skipped unless
QBO_LIVE=1; needs QBO_CLIENT_ID, QBO_CLIENT_SECRET, QBO_REFRESH_TOKEN and QBO_REALM_ID (from
`.env`). Writes synthetic journal entries into the sandbox and never touches production
(QBO_ENVIRONMENT must be sandbox). Prints no secrets.

    QBO_LIVE=1 pytest -m quickbooks_live
"""

import os
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx2
import pytest

from app.config import Settings
from app.domain.money import Money
from app.integrations.accounting.base import ApprovedExpenseClaim
from app.integrations.accounting.quickbooks import (
    API_BASE,
    MINOR_VERSION,
    FileTokenStore,
    QuickBooksExportAdapter,
    QuickBooksTokens,
    doc_number,
)
from tests.fixtures.exports import approved_claim, line

pytestmark = [
    pytest.mark.quickbooks_live,
    pytest.mark.skipif(os.environ.get("QBO_LIVE") != "1", reason="set QBO_LIVE=1 to run"),
]

LIABILITY = "Expense Claims Payable"
APPROVED_AT = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)


class Sandbox:
    def __init__(self) -> None:
        settings = Settings()
        if settings.qbo_environment != "sandbox":
            pytest.fail("The live test only runs against a sandbox company.")
        values = (
            settings.qbo_client_id,
            settings.qbo_client_secret,
            settings.qbo_refresh_token,
            settings.qbo_realm_id,
        )
        if not all(values):
            pytest.fail("QBO_CLIENT_ID, QBO_CLIENT_SECRET, QBO_REFRESH_TOKEN, QBO_REALM_ID needed.")
        client_id, secret, refresh, realm = values
        assert client_id and secret and refresh and realm  # for mypy
        self.realm = realm
        self.client = httpx2.Client(timeout=30)
        self.tokens = QuickBooksTokens(
            self.client,
            client_id.get_secret_value(),
            secret.get_secret_value(),
            FileTokenStore(settings.qbo_token_store_path, refresh.get_secret_value()),
        )
        self.base = f"{API_BASE['sandbox']}/v3/company/{realm}"

    def api(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        params = {"minorversion": MINOR_VERSION, **kwargs.pop("params", {})}
        headers = {
            "Authorization": f"Bearer {self.tokens.access_token()}",
            "Accept": "application/json",
        }
        response = self.client.request(
            method, self.base + path, params=params, headers=headers, **kwargs
        )
        assert response.status_code < 400, f"{method} {path}: HTTP {response.status_code}"
        body: dict[str, Any] = response.json()
        return body

    def account_id(self, name: str, **create: str) -> str:
        # Names are constants in this file, never input.
        query = f"SELECT Id FROM Account WHERE Name = '{name}'"  # noqa: S608
        found = self.api("GET", "/query", params={"query": query})
        accounts = found.get("QueryResponse", {}).get("Account", [])
        if accounts:
            account_id: str = accounts[0]["Id"]
            return account_id
        created: str = self.api("POST", "/account", json={"Name": name, **create})["Account"]["Id"]
        return created


@pytest.fixture(scope="module")
def sandbox() -> Sandbox:
    return Sandbox()


def synthetic_claim(meals_account: str, travel_account: str) -> ApprovedExpenseClaim:
    """A two-expense report: one entry, a debit per expense, the total credited."""
    return approved_claim(
        title="Client visit (synthetic test)",
        approved_at=APPROVED_AT,
        lines=[
            line(
                merchant="Acme Bistro (synthetic test)",
                amount=Money(Decimal("48.27"), "USD"),
                category_external_mapping={"quickbooks": {"expense_account_id": meals_account}},
                project_code="P-1",
            ),
            line(
                merchant="Metro Cab (synthetic test)",
                amount=Money(Decimal("21.50"), "USD"),
                category_external_mapping={"quickbooks": {"expense_account_id": travel_account}},
            ),
        ],
    )


def test_export_creates_one_balanced_entry_and_retries_find_it(sandbox: Sandbox) -> None:
    credit = sandbox.account_id(
        LIABILITY, AccountType="Other Current Liability", AccountSubType="OtherCurrentLiabilities"
    )
    expense = sandbox.account_id("Meals and Entertainment")
    travel = sandbox.account_id("Travel")
    claim = synthetic_claim(expense, travel)

    def adapter() -> QuickBooksExportAdapter:
        return QuickBooksExportAdapter(
            sandbox.client,
            sandbox.tokens,
            realm_id=sandbox.realm,
            environment="sandbox",
            credit_account_id=credit,
        )

    first = adapter().export_claim(claim)
    again = adapter().export_claim(claim)

    assert again == first
    entry_id = first.external_reference.removeprefix("JournalEntry:")
    entry = sandbox.api("GET", f"/journalentry/{entry_id}")["JournalEntry"]
    assert entry["DocNumber"] == doc_number(claim.claim_id)
    assert entry["TxnDate"] == APPROVED_AT.date().isoformat()
    lines = sorted(
        (
            line["JournalEntryLineDetail"]["PostingType"],
            line["Amount"],
            line["JournalEntryLineDetail"]["AccountRef"]["value"],
        )
        for line in entry["Line"]
    )
    assert lines == sorted(
        [("Credit", 69.77, credit), ("Debit", 48.27, expense), ("Debit", 21.5, travel)]
    )
    # DocNumber is generated from hex characters.
    query = f"SELECT Id FROM JournalEntry WHERE DocNumber = '{entry['DocNumber']}'"  # noqa: S608
    same_number = sandbox.api("GET", "/query", params={"query": query})
    assert len(same_number["QueryResponse"]["JournalEntry"]) == 1
