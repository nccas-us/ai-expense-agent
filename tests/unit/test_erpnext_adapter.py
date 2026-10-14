"""ERPNext adapter against a mocked HTTP transport (no network). The live check against a real
instance is the opt-in `tests/integration/test_erpnext_live.py`."""

import json
import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any, ClassVar

import httpx2
import pytest

from app.config import Settings
from app.domain.money import Money
from app.integrations.accounting.base import ApprovedExpenseClaim, ExportRejected, ExportUnavailable
from app.integrations.accounting.erpnext import ERPNextExportAdapter
from app.integrations.accounting.factory import build_export_adapter
from tests.fixtures.exports import approved_claim, line

CLAIM_ID = uuid.UUID("5c1a0000-0000-4000-8000-000000000001")
MAPPING = {"erpnext": {"expense_account": "Meals - ED", "cost_center": "Sales - ED"}}


def claim(**overrides: Any) -> ApprovedExpenseClaim:
    overrides.setdefault("category_external_mapping", MAPPING)
    overrides.setdefault("project_code", "P-1")
    return approved_claim(overrides.pop("claim_id", CLAIM_ID), **overrides)


Handler = Callable[[httpx2.Request], httpx2.Response]


class FakeERPNext:
    """Just enough of Frappe's REST API: Company read, Journal Entry list and insert."""

    def __init__(self, currency: str = "USD") -> None:
        self.currency = currency
        self.entries: list[dict[str, Any]] = []
        self.requests: list[httpx2.Request] = []
        self.fail_next: httpx2.Response | Exception | None = None

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.fail_next is not None:
            failure, self.fail_next = self.fail_next, None
            if isinstance(failure, Exception):
                raise failure
            return failure
        path = request.url.path
        if path == "/api/resource/Company/Expense Demo":
            return httpx2.Response(200, json={"data": {"default_currency": self.currency}})
        if path == "/api/resource/Journal Entry" and request.method == "GET":
            filters = json.loads(request.url.params["filters"])
            key = next(value for field, _, value in filters if field == "cheque_no")
            found = [{"name": e["name"]} for e in self.entries if e["cheque_no"] == key]
            return httpx2.Response(200, json={"data": found[:1]})
        if path == "/api/resource/Journal Entry" and request.method == "POST":
            entry = json.loads(request.content)
            entry["name"] = f"ACC-JV-2026-{len(self.entries) + 1:05d}"
            self.entries.append(entry)
            return httpx2.Response(200, json={"data": entry})
        return httpx2.Response(404, json={"exc_type": "DoesNotExistError"})


def adapter(server: FakeERPNext, **kw: Any) -> ERPNextExportAdapter:
    client = httpx2.Client(
        base_url="http://erpnext.test",
        transport=httpx2.MockTransport(server),
        headers={"Authorization": "token key:secret"},
    )
    return ERPNextExportAdapter(
        client, company="Expense Demo", credit_account="Expense Claims Payable - ED", **kw
    )


class TestJournalEntry:
    def test_posts_a_submitted_balanced_entry(self) -> None:
        server = FakeERPNext()
        result = adapter(server).export_claim(claim())

        assert result.external_reference == "ACC-JV-2026-00001"
        [entry] = server.entries
        assert entry["doctype"] == "Journal Entry"
        # Booked on the approval date: that's when the company owes the employee.
        assert (entry["company"], entry["posting_date"], entry["docstatus"]) == (
            "Expense Demo",
            "2026-10-13",
            1,
        )
        assert (entry["cheque_no"], entry["cheque_date"]) == (
            f"expense-claim:{CLAIM_ID}",
            "2026-10-13",
        )
        assert entry["accounts"] == [
            {
                "account": "Meals - ED",
                "debit_in_account_currency": "48.27",
                "user_remark": "2026-10-10 | Acme Bistro | Client lunch | Project P-1",
                "cost_center": "Sales - ED",
            },
            {"account": "Expense Claims Payable - ED", "credit_in_account_currency": "48.27"},
        ]
        assert entry["user_remark"] == f"Expense report {CLAIM_ID} | Client visit"

    def test_a_report_becomes_one_entry_with_a_debit_per_expense(self) -> None:
        server = FakeERPNext()
        travel = {"erpnext": {"expense_account": "Travel Expenses - ED"}}
        report = approved_claim(
            CLAIM_ID,
            lines=[
                line(category_external_mapping=MAPPING, amount=Money(Decimal("48.27"), "USD")),
                line(
                    merchant="Metro Cab",
                    category_external_mapping=travel,
                    amount=Money(Decimal("21.50"), "USD"),
                ),
            ],
        )
        adapter(server).export_claim(report)

        [entry] = server.entries
        rows = [
            (
                row["account"],
                row.get("debit_in_account_currency"),
                row.get("credit_in_account_currency"),
            )
            for row in entry["accounts"]
        ]
        assert rows == [
            ("Meals - ED", "48.27", None),
            ("Travel Expenses - ED", "21.50", None),
            ("Expense Claims Payable - ED", None, "69.77"),
        ]

    def test_amount_is_a_decimal_string_never_a_float(self) -> None:
        server = FakeERPNext()
        adapter(server).export_claim(claim(amount=Money(Decimal("0.10"), "USD")))
        raw = server.requests[-1].content.decode()
        assert '"debit_in_account_currency":"0.10"' in raw.replace(" ", "")

    def test_default_cost_center_applies_when_unmapped(self) -> None:
        server = FakeERPNext()
        mapping = {"erpnext": {"expense_account": "Meals - ED"}}
        adapter(server, default_cost_center="Main - ED").export_claim(
            claim(category_external_mapping=mapping)
        )
        assert server.entries[0]["accounts"][0]["cost_center"] == "Main - ED"

    def test_retry_finds_the_existing_entry(self) -> None:
        server = FakeERPNext()
        first = adapter(server).export_claim(claim())
        again = adapter(server).export_claim(claim())
        assert again.external_reference == first.external_reference
        assert len(server.entries) == 1

    def test_lookup_excludes_cancelled_entries(self) -> None:
        server = FakeERPNext()
        adapter(server).export_claim(claim())
        lookup = next(r for r in server.requests if r.method == "GET" and "filters" in r.url.params)
        filters = json.loads(lookup.url.params["filters"])
        assert ["docstatus", "!=", 2] in filters

    def test_company_currency_is_read_once(self) -> None:
        server = FakeERPNext()
        client = adapter(server)
        client.export_claim(claim())
        client.export_claim(claim(claim_id=uuid.uuid4(), idempotency_key="expense-claim:x"))
        company_reads = [r for r in server.requests if "Company" in r.url.path]
        assert len(company_reads) == 1


class TestRejections:
    @pytest.mark.parametrize(
        "mapping",
        [{}, {"erpnext": {}}, {"erpnext": {"expense_account": ""}}, {"quickbooks": {"x": 1}}],
    )
    def test_unmapped_category(self, mapping: dict[str, Any]) -> None:
        server = FakeERPNext()
        with pytest.raises(ExportRejected) as caught:
            adapter(server).export_claim(claim(category_external_mapping=mapping))
        assert caught.value.code == "ERPNEXT_ACCOUNT_NOT_MAPPED"
        assert server.requests == []

    def test_foreign_currency_is_refused(self) -> None:
        server = FakeERPNext(currency="EUR")
        with pytest.raises(ExportRejected) as caught:
            adapter(server).export_claim(claim())
        assert caught.value.code == "ERPNEXT_CURRENCY_MISMATCH"
        assert server.entries == []

    @pytest.mark.parametrize(
        ("response", "error", "code"),
        [
            (httpx2.Response(401), ExportRejected, "ERPNEXT_AUTH_FAILED"),
            (httpx2.Response(403), ExportRejected, "ERPNEXT_AUTH_FAILED"),
            # Frappe's validation error: closed period, unknown account, ...
            (
                httpx2.Response(417, json={"exc": "secret value"}),
                ExportRejected,
                "ERPNEXT_HTTP_417",
            ),
            (httpx2.Response(429), ExportUnavailable, "ERPNEXT_HTTP_429"),
            (httpx2.Response(502), ExportUnavailable, "ERPNEXT_HTTP_502"),
            (httpx2.Response(200, text="<html>"), ExportUnavailable, "ERPNEXT_BAD_RESPONSE"),
            (httpx2.ConnectError("refused"), ExportUnavailable, "ERPNEXT_UNREACHABLE"),
            (httpx2.ReadTimeout("slow"), ExportUnavailable, "ERPNEXT_TIMEOUT"),
        ],
    )
    def test_errors_map_to_retryable_or_not(
        self, response: httpx2.Response | Exception, error: type[Exception], code: str
    ) -> None:
        server = FakeERPNext()
        server.fail_next = response
        with pytest.raises(error) as caught:
            adapter(server).export_claim(claim())
        assert caught.value.code == code  # type: ignore[attr-defined]
        assert "secret value" not in str(caught.value)


class TestSettings:
    BASE: ClassVar[dict[str, Any]] = {
        "_env_file": None,
        "database_url": "postgresql+psycopg://u:p@h/db",
    }
    ERPNEXT: ClassVar[dict[str, Any]] = {
        "export_adapter": "erpnext",
        "erpnext_url": "http://localhost:18080",
        "erpnext_api_key": "key",
        "erpnext_api_secret": "s3cr3t-value",
        "erpnext_company": "Expense Demo",
        "erpnext_credit_account": "Expense Claims Payable - ED",
    }

    def test_requires_its_settings(self) -> None:
        with pytest.raises(ValueError, match="ERPNEXT_URL, ERPNEXT_API_KEY"):
            Settings(**self.BASE, export_adapter="erpnext")

    def test_lease_must_outlive_three_requests(self) -> None:
        with pytest.raises(ValueError, match="3 x ERPNEXT_TIMEOUT_SECONDS"):
            Settings(**self.BASE, **self.ERPNEXT, erpnext_timeout_seconds=100)

    def test_allowed_in_production_and_secrets_stay_hidden(self) -> None:
        settings = Settings(
            **self.BASE,
            **self.ERPNEXT,
            app_env="production",
            ai_provider="anthropic",
            public_base_url="https://expenses.example.com",
        )
        assert "s3cr3t-value" not in repr(settings)
        assert "s3cr3t-value" not in str(settings.model_dump())
        assert build_export_adapter(settings).name == "erpnext"
