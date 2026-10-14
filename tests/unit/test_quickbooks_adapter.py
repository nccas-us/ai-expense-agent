"""QuickBooks adapter against a mocked HTTP transport (no network). The live sandbox check is
the opt-in `tests/integration/test_quickbooks_live.py` (QBO_LIVE=1)."""

import json
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import quote

import httpx2
import pytest

from app.config import Settings
from app.domain.expenses.exports import export_idempotency_key
from app.domain.money import Money
from app.integrations.accounting.base import ApprovedExpenseClaim, ExportRejected, ExportUnavailable
from app.integrations.accounting.factory import build_export_adapter
from app.integrations.accounting.quickbooks import (
    TOKEN_URL,
    FileTokenStore,
    QuickBooksExportAdapter,
    QuickBooksTokens,
    doc_number,
    request_id,
)
from tests.fixtures.exports import approved_claim, line

CLAIM_ID = uuid.UUID("5c1a0000-0000-4000-8000-000000000002")
REALM = "9341450000000000"


def claim(**overrides: Any) -> ApprovedExpenseClaim:
    overrides.setdefault("category_external_mapping", {"quickbooks": {"expense_account_id": "13"}})
    overrides.setdefault("client_name", "Globex")
    return approved_claim(overrides.pop("claim_id", CLAIM_ID), **overrides)


class MemoryStore:
    def __init__(self, token: str = "refresh-1") -> None:  # noqa: S107 (a fake token)
        self.token = token
        self.saved: list[str] = []

    def load(self) -> str:
        return self.token

    def save(self, refresh_token: str) -> None:
        self.token = refresh_token
        self.saved.append(refresh_token)


class FakeIntuit:
    """OAuth token endpoint plus the bits of the Accounting API the adapter uses."""

    def __init__(self, currency: str = "USD") -> None:
        self.currency = currency
        self.entries: dict[str, dict[str, Any]] = {}  # requestid -> entry
        self.requests: list[httpx2.Request] = []
        self.refreshes = 0
        self.rotate = True
        self.queue: list[httpx2.Response | Exception] = []  # forced responses for API calls

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if str(request.url) == TOKEN_URL:
            self.refreshes += 1
            refresh = f"refresh-{self.refreshes + 1}" if self.rotate else "refresh-1"
            return httpx2.Response(
                200,
                json={
                    "access_token": f"access-{self.refreshes}",
                    "refresh_token": refresh,
                    "expires_in": 3600,
                },
            )
        if self.queue:
            forced = self.queue.pop(0)
            if isinstance(forced, Exception):
                raise forced
            return forced
        path = request.url.path.removeprefix(f"/v3/company/{REALM}")
        if path == "/preferences":
            return httpx2.Response(
                200,
                json={"Preferences": {"CurrencyPrefs": {"HomeCurrency": {"value": self.currency}}}},
            )
        if path == "/query":
            number = request.url.params["query"].split("'")[1]
            found = [{"Id": e["Id"]} for e in self.entries.values() if e.get("DocNumber") == number]
            return httpx2.Response(
                200, json={"QueryResponse": {"JournalEntry": found} if found else {}}
            )
        if path == "/journalentry" and request.method == "POST":
            rid = request.url.params["requestid"]
            if rid not in self.entries:  # Intuit's requestid deduplication
                entry = json.loads(request.content)
                entry["Id"] = str(100 + len(self.entries))
                self.entries[rid] = entry
            return httpx2.Response(200, json={"JournalEntry": self.entries[rid]})
        return httpx2.Response(404)


def adapter(server: FakeIntuit, store: MemoryStore | None = None) -> QuickBooksExportAdapter:
    client = httpx2.Client(transport=httpx2.MockTransport(server))
    tokens = QuickBooksTokens(client, "client-id", "client-secret", store or MemoryStore())
    return QuickBooksExportAdapter(
        client, tokens, realm_id=REALM, environment="sandbox", credit_account_id="1150040000"
    )


class TestJournalEntry:
    def test_posts_a_balanced_entry_to_the_mapped_accounts(self) -> None:
        server = FakeIntuit()
        result = adapter(server).export_claim(claim())

        assert result.external_reference == "JournalEntry:100"
        [entry] = server.entries.values()
        # Booked on the approval date: that's when the company owes the employee.
        assert (entry["TxnDate"], entry["DocNumber"]) == ("2026-10-13", doc_number(CLAIM_ID))
        lines = [
            (
                line["JournalEntryLineDetail"]["PostingType"],
                line["Amount"],
                line["JournalEntryLineDetail"]["AccountRef"]["value"],
            )
            for line in entry["Line"]
        ]
        assert lines == [("Debit", 48.27, "13"), ("Credit", 48.27, "1150040000")]
        assert entry["PrivateNote"] == f"Expense report {CLAIM_ID} | Client visit"
        assert entry["Line"][0]["Description"] == "2026-10-10 | Acme Bistro | Client lunch"
        post = next(
            r for r in server.requests if r.method == "POST" and "journalentry" in r.url.path
        )
        assert post.url.params["minorversion"] == "75"
        assert post.headers["Authorization"] == "Bearer access-1"

    def test_a_report_becomes_one_entry_with_a_debit_per_expense(self) -> None:
        server = FakeIntuit()
        report = approved_claim(
            CLAIM_ID,
            lines=[
                line(category_external_mapping={"quickbooks": {"expense_account_id": "13"}}),
                line(
                    merchant="Metro Cab",
                    amount=Money(Decimal("21.50"), "USD"),
                    category_external_mapping={"quickbooks": {"expense_account_id": "22"}},
                ),
            ],
        )
        adapter(server).export_claim(report)
        [entry] = server.entries.values()
        rows = [
            (
                row["JournalEntryLineDetail"]["PostingType"],
                row["Amount"],
                row["JournalEntryLineDetail"]["AccountRef"]["value"],
            )
            for row in entry["Line"]
        ]
        assert rows == [
            ("Debit", 48.27, "13"),
            ("Debit", 21.5, "22"),
            ("Credit", 69.77, "1150040000"),
        ]

    def test_one_unmapped_line_rejects_the_whole_report(self) -> None:
        server = FakeIntuit()
        report = approved_claim(
            CLAIM_ID,
            lines=[
                line(category_external_mapping={"quickbooks": {"expense_account_id": "13"}}),
                line(category_external_mapping={}),
            ],
        )
        with pytest.raises(ExportRejected, match="QBO_ACCOUNT_NOT_MAPPED"):
            adapter(server).export_claim(report)
        assert server.entries == {}

    def test_requestid_fits_intuits_limit_after_url_encoding(self) -> None:
        # Found against the sandbox: "expense-claim:<uuid>" is 50 chars but 52 once the colon
        # is encoded, and Intuit rejects it (Fault 6000).
        rid = request_id(export_idempotency_key(CLAIM_ID))
        assert rid == request_id(export_idempotency_key(CLAIM_ID))
        assert len(quote(rid, safe="")) <= 50
        assert rid != request_id(export_idempotency_key(uuid.uuid4()))

    def test_doc_number_fits_21_characters(self) -> None:
        assert len(doc_number(CLAIM_ID)) == 21
        assert doc_number(CLAIM_ID).isalnum()

    def test_retry_returns_the_existing_entry(self) -> None:
        server = FakeIntuit()
        first = adapter(server).export_claim(claim())
        again = adapter(server).export_claim(claim())
        assert again == first
        assert len(server.entries) == 1
        posts = [r for r in server.requests if r.method == "POST" and "journalentry" in r.url.path]
        assert len(posts) == 1  # the DocNumber lookup found it; no second create

    @pytest.mark.parametrize(
        ("amount", "ok"),
        [("48.27", True), ("48.270", True), ("0.01", True), ("48.275", False), ("1.0001", False)],
    )
    def test_amounts_must_be_whole_cents(self, amount: str, ok: bool) -> None:
        server = FakeIntuit()
        target = claim(amount=Money(Decimal(amount), "USD"))
        if ok:
            adapter(server).export_claim(target)
            assert next(iter(server.entries.values()))["Line"][0]["Amount"] == float(amount)
        else:
            with pytest.raises(ExportRejected, match="QBO_AMOUNT_PRECISION"):
                adapter(server).export_claim(target)


class TestTokens:
    def test_rotated_refresh_token_is_saved_before_use(self) -> None:
        server, store = FakeIntuit(), MemoryStore()
        adapter(server, store).export_claim(claim())
        assert store.saved == ["refresh-2"]
        assert server.refreshes == 1

    def test_access_token_is_reused_until_near_expiry(self) -> None:
        server = FakeIntuit()
        client = adapter(server)
        client.export_claim(claim())
        client.export_claim(claim(claim_id=uuid.uuid4(), idempotency_key="expense-claim:2"))
        assert server.refreshes == 1

    def test_a_401_refreshes_once_and_retries(self) -> None:
        server = FakeIntuit()
        server.queue = [httpx2.Response(401)]
        adapter(server).export_claim(claim())
        assert server.refreshes == 2
        assert len(server.entries) == 1

    def test_expired_refresh_token_needs_a_person(self) -> None:
        def handler(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(400, json={"error": "invalid_grant"})

        client = httpx2.Client(transport=httpx2.MockTransport(handler))
        tokens = QuickBooksTokens(client, "id", "secret", MemoryStore())
        with pytest.raises(ExportRejected, match="QBO_AUTH_FAILED"):
            tokens.access_token()

    def test_file_store_seeds_then_keeps_the_newest(self, tmp_path: Path) -> None:
        store = FileTokenStore(tmp_path / "qbo" / "refresh_token", "from-env")
        assert store.load() == "from-env"
        store.save("rotated")
        assert store.load() == "rotated"
        assert FileTokenStore(tmp_path / "qbo" / "refresh_token", "from-env").load() == "rotated"


class TestRejections:
    @pytest.mark.parametrize(
        "mapping",
        [{}, {"quickbooks": {}}, {"quickbooks": {"expense_account_id": ""}}, {"erpnext": {}}],
    )
    def test_unmapped_category(self, mapping: dict[str, Any]) -> None:
        server = FakeIntuit()
        with pytest.raises(ExportRejected, match="QBO_ACCOUNT_NOT_MAPPED"):
            adapter(server).export_claim(claim(category_external_mapping=mapping))
        assert server.requests == []

    def test_foreign_currency_is_refused(self) -> None:
        with pytest.raises(ExportRejected, match="QBO_CURRENCY_MISMATCH"):
            adapter(FakeIntuit(currency="CAD")).export_claim(claim())

    @pytest.mark.parametrize(
        ("response", "error", "code"),
        [
            (
                httpx2.Response(
                    400,
                    json={"Fault": {"Error": [{"code": "6000", "Detail": "secret value"}]}},
                ),
                ExportRejected,
                "QBO_FAULT_6000",
            ),
            (httpx2.Response(400, text="nope"), ExportRejected, "QBO_HTTP_400"),
            (httpx2.Response(403), ExportRejected, "QBO_AUTH_FAILED"),
            (httpx2.Response(429), ExportUnavailable, "QBO_HTTP_429"),
            (httpx2.Response(503), ExportUnavailable, "QBO_HTTP_503"),
            (httpx2.ConnectError("refused"), ExportUnavailable, "QBO_UNREACHABLE"),
            (httpx2.ReadTimeout("slow"), ExportUnavailable, "QBO_TIMEOUT"),
        ],
    )
    def test_errors_map_to_retryable_or_not(
        self, response: httpx2.Response | Exception, error: type[Exception], code: str
    ) -> None:
        server = FakeIntuit()
        server.queue = [response]
        with pytest.raises(error) as caught:
            adapter(server).export_claim(claim())
        assert caught.value.code == code  # type: ignore[attr-defined]
        assert "secret value" not in str(caught.value)


class TestSettings:
    BASE: ClassVar[dict[str, Any]] = {
        "_env_file": None,
        "database_url": "postgresql+psycopg://u:p@h/db",
    }
    QBO: ClassVar[dict[str, Any]] = {
        "export_adapter": "quickbooks",
        "qbo_client_id": "id",
        "qbo_client_secret": "c1ient-s3cret",
        "qbo_refresh_token": "r3fresh-t0ken",
        "qbo_realm_id": REALM,
        "qbo_credit_account_id": "1150040000",
    }

    def test_requires_its_settings(self) -> None:
        with pytest.raises(ValueError, match="QBO_CLIENT_ID, QBO_CLIENT_SECRET"):
            Settings(**self.BASE, export_adapter="quickbooks")

    def test_lease_must_outlive_the_calls(self) -> None:
        with pytest.raises(ValueError, match="5 x QBO_TIMEOUT_SECONDS"):
            Settings(**self.BASE, **self.QBO, qbo_timeout_seconds=100)

    def test_secrets_stay_hidden_and_factory_builds_it(self, tmp_path: Path) -> None:
        settings = Settings(
            **self.BASE,
            **self.QBO,
            app_env="production",
            ai_provider="anthropic",
            qbo_environment="production",
            public_base_url="https://expenses.example.com",
            qbo_token_store_path=tmp_path / "token",
        )
        for secret in ("c1ient-s3cret", "r3fresh-t0ken"):
            assert secret not in repr(settings)
            assert secret not in str(settings.model_dump())
        assert build_export_adapter(settings).name == "quickbooks"
