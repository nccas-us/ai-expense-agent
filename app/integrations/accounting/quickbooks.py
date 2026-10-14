"""QuickBooks Online export adapter (ADR-017, ADR-019): an approved expense report becomes one
Journal Entry that debits each expense's category account and credits the report total to a
configured liability account (for example "Expense Claims Payable"). That records what the
company owes the employee; it is not a payment, and nothing here moves money.

Idempotency, twice over:
- Every create sends a `requestid` derived from the claim's idempotency key, so Intuit itself
  returns the original entry for a repeated request.
- The entry's DocNumber is derived from the claim ID, and the adapter looks it up before
  creating, which also covers retries outside Intuit's `requestid` window.

Authentication is OAuth 2.0. The refresh token is long-lived and may be rotated on use;
`TokenStore` persists the newest one. Access tokens live about an hour and are kept in memory.

Per-category mapping lives in `expense_categories.external_mapping_json`:
    {"quickbooks": {"expense_account_id": "13"}}
"""

import hashlib
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

import httpx2

from app.integrations.accounting.base import (
    ApprovedExpenseClaim,
    ExportRejected,
    ExportResult,
    ExportUnavailable,
)

ADAPTER_NAME = "quickbooks"
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"  # noqa: S105 (a URL)
API_BASE = {
    "sandbox": "https://sandbox-quickbooks.api.intuit.com",
    "production": "https://quickbooks.api.intuit.com",
}
MINOR_VERSION = "75"
# QuickBooks DocNumber holds at most 21 characters.
_DOC_NUMBER_PREFIX = "EC"
_NOTE_LIMIT = 4000
_CENT = Decimal("0.01")
# Refresh this long before the access token's stated expiry.
_EXPIRY_MARGIN_SECONDS = 120


def request_id(idempotency_key: str) -> str:
    """Intuit's `requestid` for the key. At most 50 characters *after URL encoding* (found
    against the sandbox: the key's colon became %3A and pushed it over), so use hex only."""
    return hashlib.sha256(idempotency_key.encode()).hexdigest()[:40]


def doc_number(claim_id: uuid.UUID) -> str:
    """Stable, unique enough per company (76 bits of the claim ID), and within 21 chars."""
    return _DOC_NUMBER_PREFIX + claim_id.hex[:19].upper()


class TokenStore(Protocol):
    """Where the current refresh token lives. Production should back this with a secret
    manager; FileTokenStore is for development."""

    def load(self) -> str: ...

    def save(self, refresh_token: str) -> None: ...


class FileTokenStore:
    """The newest refresh token in a local file (under gitignored `var/`), seeded from
    configuration the first time."""

    def __init__(self, path: Path, initial: str) -> None:
        self._path = path
        self._initial = initial

    def load(self) -> str:
        if self._path.exists():
            stored = self._path.read_text(encoding="utf-8").strip()
            if stored:
                return stored
        return self._initial

    def save(self, refresh_token: str) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(".tmp")
        temporary.write_text(refresh_token, encoding="utf-8")
        temporary.replace(self._path)  # atomic: a crash never leaves half a token


class QuickBooksTokens:
    """Access tokens from the refresh token, refreshed when near expiry or after a 401."""

    def __init__(
        self,
        client: httpx2.Client,
        client_id: str,
        client_secret: str,
        store: TokenStore,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._auth = (client_id, client_secret)
        self._store = store
        self._clock = clock
        self._access: str | None = None
        self._expires_at = 0.0
        # Refresh tokens rotate: two concurrent refreshes in one process would race.
        self._lock = threading.Lock()

    def access_token(self) -> str:
        with self._lock:
            if self._access is None or self._clock() >= self._expires_at:
                self._refresh()
            assert self._access is not None  # noqa: S101 (set by _refresh or it raised)
            return self._access

    def invalidate(self) -> None:
        with self._lock:
            self._access = None

    def _refresh(self) -> None:
        try:
            response = self._client.post(
                TOKEN_URL,
                auth=self._auth,
                data={"grant_type": "refresh_token", "refresh_token": self._store.load()},
                headers={"Accept": "application/json"},
            )
        except httpx2.TimeoutException as exc:
            raise ExportUnavailable("QBO_TIMEOUT") from exc
        except httpx2.TransportError as exc:
            raise ExportUnavailable("QBO_UNREACHABLE") from exc
        if response.status_code in (400, 401):
            # invalid_grant: the refresh token expired or was revoked. A person has to
            # reconnect the app; retrying can't fix it.
            raise ExportRejected("QBO_AUTH_FAILED")
        if response.status_code == 429 or response.status_code >= 500:
            raise ExportUnavailable(f"QBO_HTTP_{response.status_code}")
        if response.status_code != 200:
            raise ExportRejected(f"QBO_HTTP_{response.status_code}")
        payload = response.json()
        access, refresh = payload.get("access_token"), payload.get("refresh_token")
        if not isinstance(access, str) or not isinstance(refresh, str):
            raise ExportUnavailable("QBO_BAD_RESPONSE")
        self._store.save(refresh)  # before using the new access token: never lose a rotation
        self._access = access
        expires_in = float(payload.get("expires_in", 3600))
        self._expires_at = self._clock() + max(expires_in - _EXPIRY_MARGIN_SECONDS, 0)


class QuickBooksExportAdapter:
    def __init__(
        self,
        client: httpx2.Client,
        tokens: QuickBooksTokens,
        *,
        realm_id: str,
        environment: str,
        credit_account_id: str,
    ) -> None:
        self._client = client
        self._tokens = tokens
        self._base = f"{API_BASE[environment]}/v3/company/{realm_id}"
        self._credit_account_id = credit_account_id
        self._home_currency: str | None = None

    @classmethod
    def connect(
        cls,
        *,
        client_id: str,
        client_secret: str,
        store: TokenStore,
        realm_id: str,
        environment: str,
        credit_account_id: str,
        timeout_seconds: float,
    ) -> "QuickBooksExportAdapter":
        client = httpx2.Client(timeout=timeout_seconds)
        tokens = QuickBooksTokens(client, client_id, client_secret, store)
        return cls(
            client,
            tokens,
            realm_id=realm_id,
            environment=environment,
            credit_account_id=credit_account_id,
        )

    @property
    def name(self) -> str:
        return ADAPTER_NAME

    def export_claim(self, claim: ApprovedExpenseClaim) -> ExportResult:
        debits: list[dict[str, Any]] = []
        for line in claim.lines:
            mapping = line.category_external_mapping.get("quickbooks")
            account_id = mapping.get("expense_account_id") if isinstance(mapping, Mapping) else None
            if not isinstance(account_id, str) or not account_id:
                raise ExportRejected("QBO_ACCOUNT_NOT_MAPPED")
            description = (
                f"{line.transaction_date.isoformat()} | {line.merchant} | {line.business_purpose}"
            )
            debits.append(
                _line(_amount(line.amount.amount), "Debit", account_id, description[:4000])
            )
        if not debits:
            raise ExportRejected("QBO_EMPTY_REPORT")
        total = _amount(claim.total.amount)
        if self._currency() != claim.total.currency:
            raise ExportRejected("QBO_CURRENCY_MISMATCH")

        number = doc_number(claim.claim_id)
        existing = self._find(number)
        if existing is not None:
            return ExportResult(external_reference=existing)

        entry = {
            # Booked when approved: that's when the company owes the employee.
            "TxnDate": claim.approved_at.date().isoformat(),
            "DocNumber": number,
            "PrivateNote": _note(claim),
            "Line": [
                *debits,
                _line(total, "Credit", self._credit_account_id, claim.title[:4000]),
            ],
        }
        body = self._request(
            "POST",
            "/journalentry",
            params={"requestid": request_id(claim.idempotency_key)},
            json=entry,
        )
        entry_id = (body.get("JournalEntry") or {}).get("Id")
        if not isinstance(entry_id, str) or not entry_id:
            raise ExportUnavailable("QBO_BAD_RESPONSE")
        return ExportResult(external_reference=f"JournalEntry:{entry_id}")

    def _currency(self) -> str:
        if self._home_currency is None:
            body = self._request("GET", "/preferences")
            prefs = (body.get("Preferences") or {}).get("CurrencyPrefs") or {}
            currency = (prefs.get("HomeCurrency") or {}).get("value")
            if not isinstance(currency, str):
                raise ExportUnavailable("QBO_BAD_RESPONSE")
            self._home_currency = currency
        return self._home_currency

    def _find(self, number: str) -> str | None:
        # The number is generated from hex characters only, so it is safe inside the quotes.
        query = f"SELECT Id FROM JournalEntry WHERE DocNumber = '{number}'"  # noqa: S608
        body = self._request("GET", "/query", params={"query": query})
        entries = (body.get("QueryResponse") or {}).get("JournalEntry") or []
        if entries and isinstance(entries[0].get("Id"), str):
            return f"JournalEntry:{entries[0]['Id']}"
        return None

    def _request(
        self, method: str, path: str, *, params: dict[str, str] | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        query = {"minorversion": MINOR_VERSION, **(params or {})}
        for attempt in (1, 2):
            headers = {
                "Authorization": f"Bearer {self._tokens.access_token()}",
                "Accept": "application/json",
            }
            try:
                response = self._client.request(
                    method, self._base + path, params=query, headers=headers, **kwargs
                )
            except httpx2.TimeoutException as exc:
                raise ExportUnavailable("QBO_TIMEOUT") from exc
            except httpx2.TransportError as exc:
                raise ExportUnavailable("QBO_UNREACHABLE") from exc
            if response.status_code == 401 and attempt == 1:
                # The access token was revoked or expired early: refresh once and retry.
                self._tokens.invalidate()
                continue
            return _parse(response)
        raise ExportRejected("QBO_AUTH_FAILED")


def _parse(response: httpx2.Response) -> dict[str, Any]:
    status = response.status_code
    if status in (401, 403):
        raise ExportRejected("QBO_AUTH_FAILED")
    if status == 429 or status >= 500:
        raise ExportUnavailable(f"QBO_HTTP_{status}")
    if status >= 400:
        # ValidationFault (closed books, inactive account, ...). Keep Intuit's error code
        # only: messages can echo document values.
        code = _fault_code(response)
        raise ExportRejected(f"QBO_FAULT_{code}" if code else f"QBO_HTTP_{status}")
    try:
        data = response.json()
    except ValueError as exc:
        raise ExportUnavailable("QBO_BAD_RESPONSE") from exc
    if not isinstance(data, dict):
        raise ExportUnavailable("QBO_BAD_RESPONSE")
    return data


def _fault_code(response: httpx2.Response) -> str | None:
    try:
        errors = response.json()["Fault"]["Error"]
        code = str(errors[0]["code"])
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    return code if code.isalnum() else None


def _amount(value: Decimal) -> float:
    """QuickBooks takes JSON numbers. Allow only cents, and only values whose float form reads
    back exactly, so the posted amount is the approved amount."""
    if value != value.quantize(_CENT):
        raise ExportRejected("QBO_AMOUNT_PRECISION")
    number = float(value)
    if Decimal(repr(number)) != value:
        raise ExportRejected("QBO_AMOUNT_PRECISION")
    return number


def _line(amount: float, posting: str, account_id: str, description: str) -> dict[str, Any]:
    return {
        "Amount": amount,
        "Description": description,
        "DetailType": "JournalEntryLineDetail",
        "JournalEntryLineDetail": {"PostingType": posting, "AccountRef": {"value": account_id}},
    }


def _note(claim: ApprovedExpenseClaim) -> str:
    parts = [f"Expense report {claim.claim_id}", claim.title]
    projects = sorted({line.project_code for line in claim.lines if line.project_code})
    if projects:
        parts.append("Projects " + ", ".join(projects))
    return " | ".join(parts)[:_NOTE_LIMIT]
