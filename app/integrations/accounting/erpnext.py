"""ERPNext/Frappe export adapter (ADR-017): an approved claim becomes a submitted Journal
Entry that debits the category's expense account and credits a configured liability account.

Journal Entry is core ERPNext accounting, so this needs no HR app and no Employee records.
The idempotency key goes into the entry's Reference Number (`cheque_no`, with `cheque_date` as
the transaction date). Before creating anything the adapter looks for a non-cancelled entry
with that reference and returns it, so a retry after a lost response finds the first entry
instead of posting a second one.

Per-category mapping lives in `expense_categories.external_mapping_json`:
    {"erpnext": {"expense_account": "Travel Expenses - AC", "cost_center": "Main - AC"}}
`cost_center` is optional (falls back to ERPNEXT_COST_CENTER).
"""

import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

import httpx2

from app.integrations.accounting.base import (
    ApprovedExpenseClaim,
    ExportRejected,
    ExportResult,
    ExportUnavailable,
)

ADAPTER_NAME = "erpnext"
_JOURNAL_ENTRY = "/api/resource/Journal%20Entry"
_REMARK_LIMIT = 500


class ERPNextExportAdapter:
    def __init__(
        self,
        client: httpx2.Client,
        *,
        company: str,
        credit_account: str,
        default_cost_center: str | None = None,
    ) -> None:
        self._client = client
        self._company = company
        self._credit_account = credit_account
        self._default_cost_center = default_cost_center
        self._company_currency: str | None = None

    @classmethod
    def connect(
        cls,
        base_url: str,
        api_key: str,
        api_secret: str,
        *,
        company: str,
        credit_account: str,
        default_cost_center: str | None,
        timeout_seconds: float,
    ) -> "ERPNextExportAdapter":
        client = httpx2.Client(
            base_url=base_url.rstrip("/"),
            timeout=timeout_seconds,
            # Token auth for an API user; never logged (the client logs URLs only).
            headers={
                "Authorization": f"token {api_key}:{api_secret}",
                "Accept": "application/json",
            },
        )
        return cls(
            client,
            company=company,
            credit_account=credit_account,
            default_cost_center=default_cost_center,
        )

    @property
    def name(self) -> str:
        return ADAPTER_NAME

    def export_claim(self, claim: ApprovedExpenseClaim) -> ExportResult:
        mapping = _erpnext_mapping(claim.category_external_mapping)
        expense_account = mapping.get("expense_account")
        if not isinstance(expense_account, str) or not expense_account:
            raise ExportRejected("ERPNEXT_ACCOUNT_NOT_MAPPED")
        cost_center = mapping.get("cost_center") or self._default_cost_center
        if self._currency() != claim.amount.currency:
            # Multi-currency entries need exchange rates; refuse rather than guess.
            raise ExportRejected("ERPNEXT_CURRENCY_MISMATCH")

        existing = self._find(claim.idempotency_key)
        if existing is not None:
            return ExportResult(external_reference=existing)

        amount = str(claim.amount.amount)
        debit: dict[str, Any] = {
            "account": expense_account,
            "debit_in_account_currency": amount,
        }
        if cost_center:
            debit["cost_center"] = cost_center
        entry = {
            "doctype": "Journal Entry",
            "voucher_type": "Journal Entry",
            "company": self._company,
            "posting_date": claim.transaction_date.isoformat(),
            "cheque_no": claim.idempotency_key,
            "cheque_date": claim.transaction_date.isoformat(),
            "user_remark": _remark(claim),
            "accounts": [
                debit,
                {"account": self._credit_account, "credit_in_account_currency": amount},
            ],
            # Submit in the same call: an approved claim is a posted entry, not a draft.
            "docstatus": 1,
        }
        body = self._request("POST", _JOURNAL_ENTRY, json=entry)
        name = (body.get("data") or {}).get("name")
        if not isinstance(name, str) or not name:
            raise ExportUnavailable("ERPNEXT_BAD_RESPONSE")
        return ExportResult(external_reference=name)

    def _currency(self) -> str:
        if self._company_currency is None:
            body = self._request("GET", f"/api/resource/Company/{quote(self._company, safe='')}")
            currency = (body.get("data") or {}).get("default_currency")
            if not isinstance(currency, str):
                raise ExportRejected("ERPNEXT_COMPANY_NOT_FOUND")
            self._company_currency = currency
        return self._company_currency

    def _find(self, key: str) -> str | None:
        params = {
            "filters": json.dumps([["cheque_no", "=", key], ["docstatus", "!=", 2]]),
            "fields": json.dumps(["name"]),
            "limit_page_length": "1",
        }
        body = self._request("GET", _JOURNAL_ENTRY, params=params)
        rows = body.get("data") or []
        if rows and isinstance(rows[0], dict) and isinstance(rows[0].get("name"), str):
            name: str = rows[0]["name"]
            return name
        return None

    def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx2.TimeoutException as exc:
            raise ExportUnavailable("ERPNEXT_TIMEOUT") from exc
        except httpx2.TransportError as exc:
            raise ExportUnavailable("ERPNEXT_UNREACHABLE") from exc
        status = response.status_code
        if status in (401, 403):
            # Credentials or permissions: a configuration problem, not worth retrying blindly.
            raise ExportRejected("ERPNEXT_AUTH_FAILED")
        if status == 404:
            raise ExportRejected("ERPNEXT_NOT_FOUND")
        if status == 429 or status >= 500:
            raise ExportUnavailable(f"ERPNEXT_HTTP_{status}")
        if status >= 400:
            # 417 is Frappe's validation error (closed period, unknown account, ...). The body
            # can echo document values, so only the status is kept.
            raise ExportRejected(f"ERPNEXT_HTTP_{status}")
        try:
            data = response.json()
        except ValueError as exc:
            raise ExportUnavailable("ERPNEXT_BAD_RESPONSE") from exc
        if not isinstance(data, dict):
            raise ExportUnavailable("ERPNEXT_BAD_RESPONSE")
        return data


def _erpnext_mapping(mapping: Mapping[str, Any]) -> Mapping[str, Any]:
    section = mapping.get("erpnext")
    return section if isinstance(section, Mapping) else {}


def _remark(claim: ApprovedExpenseClaim) -> str:
    """What a bookkeeper needs to find the expense; no employee identifiers beyond the ID."""
    parts = [
        f"Expense claim {claim.claim_id}",
        claim.merchant,
        claim.business_purpose,
    ]
    if claim.project_code:
        parts.append(f"Project {claim.project_code}")
    if claim.client_name:
        parts.append(f"Client {claim.client_name}")
    return " | ".join(parts)[:_REMARK_LIMIT]
