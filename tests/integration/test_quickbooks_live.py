"""Opt-in check of the QuickBooks adapter against a real sandbox company. Skipped unless
QBO_LIVE=1; needs QBO_CLIENT_ID, QBO_CLIENT_SECRET, QBO_REFRESH_TOKEN and QBO_REALM_ID (from
`.env`). Writes synthetic journal entries into the sandbox and never touches production
(QBO_ENVIRONMENT must be sandbox). Prints no secrets.

    QBO_LIVE=1 pytest -m quickbooks_live
"""

import os
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import httpx2
import pytest

from app.config import Settings
from app.domain.expenses.exports import export_idempotency_key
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

pytestmark = [
    pytest.mark.quickbooks_live,
    pytest.mark.skipif(os.environ.get("QBO_LIVE") != "1", reason="set QBO_LIVE=1 to run"),
]

LIABILITY = "Expense Claims Payable"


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


def synthetic_claim(expense_account_id: str) -> ApprovedExpenseClaim:
    claim_id = uuid.uuid4()
    return ApprovedExpenseClaim(
        claim_id=claim_id,
        organization_id=uuid.uuid4(),
        idempotency_key=export_idempotency_key(claim_id),
        employee_user_id=uuid.uuid4(),
        merchant="Acme Bistro (synthetic test)",
        transaction_date=date(2026, 10, 10),
        amount=Money(Decimal("48.27"), "USD"),
        category_code="MEALS",
        category_name="Meals",
        category_external_mapping={"quickbooks": {"expense_account_id": expense_account_id}},
        business_purpose="Client lunch",
        project_code="P-1",
        client_name=None,
        receipt_id=uuid.uuid4(),
        receipt_sha256="ab" * 32,
        approved_at=datetime.now(UTC),
    )


def test_export_creates_one_balanced_entry_and_retries_find_it(sandbox: Sandbox) -> None:
    credit = sandbox.account_id(
        LIABILITY, AccountType="Other Current Liability", AccountSubType="OtherCurrentLiabilities"
    )
    expense = sandbox.account_id("Meals and Entertainment")
    claim = synthetic_claim(expense)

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
    assert entry["TxnDate"] == "2026-10-10"
    lines = sorted(
        (
            line["JournalEntryLineDetail"]["PostingType"],
            line["Amount"],
            line["JournalEntryLineDetail"]["AccountRef"]["value"],
        )
        for line in entry["Line"]
    )
    assert lines == [("Credit", 48.27, credit), ("Debit", 48.27, expense)]
    # DocNumber is generated from hex characters.
    query = f"SELECT Id FROM JournalEntry WHERE DocNumber = '{entry['DocNumber']}'"  # noqa: S608
    same_number = sandbox.api("GET", "/query", params={"query": query})
    assert len(same_number["QueryResponse"]["JournalEntry"]) == 1
