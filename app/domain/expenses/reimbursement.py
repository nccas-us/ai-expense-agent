"""How an employee is reimbursed for an expense report (ADR-019).

Two methods for now: Zelle (an email address or a US mobile number) or a paper check (payee
and a US mailing address). These are personal financial details: they are shown only to the
employee, finance and admin, never written to audit events or logs, and never sent to the
accounting system. Recording them doesn't pay anyone; payment stays outside the system.
"""

import re
from dataclasses import dataclass
from enum import StrEnum


class ReimbursementMethod(StrEnum):
    ZELLE = "ZELLE"
    CHECK = "CHECK"


# Simple, deliberately strict: one @, no spaces, a dot in the domain. Zelle itself confirms.
_EMAIL = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")
_ZIP = re.compile(r"^\d{5}(-\d{4})?$")
# USPS codes: states, DC and territories (checks can be mailed to all of them).
US_STATES = frozenset(
    [
        "AL",
        "AK",
        "AZ",
        "AR",
        "CA",
        "CO",
        "CT",
        "DE",
        "DC",
        "FL",
        "GA",
        "HI",
        "ID",
        "IL",
        "IN",
        "IA",
        "KS",
        "KY",
        "LA",
        "ME",
        "MD",
        "MA",
        "MI",
        "MN",
        "MS",
        "MO",
        "MT",
        "NE",
        "NV",
        "NH",
        "NJ",
        "NM",
        "NY",
        "NC",
        "ND",
        "OH",
        "OK",
        "OR",
        "PA",
        "RI",
        "SC",
        "SD",
        "TN",
        "TX",
        "UT",
        "VT",
        "VA",
        "WA",
        "WV",
        "WI",
        "WY",
        "AS",
        "GU",
        "MP",
        "PR",
        "VI",
    ]
)


class ReimbursementError(ValueError):
    """`field` names what is wrong, for the API to point at."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


def normalize_zelle(value: str) -> str:
    """An email (lower-cased) or a US phone number as +1 and ten digits."""
    text = value.strip()
    if "@" in text:
        if len(text) > 254 or not _EMAIL.fullmatch(text):
            raise ReimbursementError("zelle_account", "Enter a valid email address.")
        return text.lower()
    digits = re.sub(r"[\s().-]", "", text)
    digits = digits.removeprefix("+1") if digits.startswith("+1") else digits
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if not re.fullmatch(r"[2-9]\d{2}[2-9]\d{6}", digits):
        raise ReimbursementError(
            "zelle_account", "Enter the email or US mobile number registered with Zelle."
        )
    return f"+1{digits}"


@dataclass(frozen=True)
class MailingAddress:
    line1: str
    line2: str | None
    city: str
    state: str
    postal_code: str


@dataclass(frozen=True)
class Reimbursement:
    method: ReimbursementMethod
    zelle_account: str | None = None
    check_payable_to: str | None = None
    check_address: MailingAddress | None = None


def _text(value: str | None, field: str, limit: int, *, required: bool = True) -> str | None:
    cleaned = " ".join((value or "").split())
    if not cleaned:
        if required:
            raise ReimbursementError(field, "This field is required.")
        return None
    if len(cleaned) > limit:
        raise ReimbursementError(field, f"At most {limit} characters.")
    return cleaned


def validated(
    method: ReimbursementMethod,
    *,
    zelle_account: str | None = None,
    check_payable_to: str | None = None,
    line1: str | None = None,
    line2: str | None = None,
    city: str | None = None,
    state: str | None = None,
    postal_code: str | None = None,
) -> Reimbursement:
    """The complete, normalized details for `method`, or ReimbursementError. Fields of the other
    method are ignored (and so dropped)."""
    if method is ReimbursementMethod.ZELLE:
        if not zelle_account or not zelle_account.strip():
            raise ReimbursementError("zelle_account", "Zelle needs your email or mobile number.")
        return Reimbursement(method, zelle_account=normalize_zelle(zelle_account))
    payee = _text(check_payable_to, "check_payable_to", 200)
    code = (state or "").strip().upper()
    if code not in US_STATES:
        raise ReimbursementError("state", "Use the two-letter US state code, e.g. CA.")
    zip_code = (postal_code or "").strip()
    if not _ZIP.fullmatch(zip_code):
        raise ReimbursementError("postal_code", "Use a 5-digit ZIP code (or ZIP+4).")
    address = MailingAddress(
        line1=_text(line1, "line1", 200) or "",
        line2=_text(line2, "line2", 200, required=False),
        city=_text(city, "city", 100) or "",
        state=code,
        postal_code=zip_code,
    )
    return Reimbursement(method, check_payable_to=payee, check_address=address)


def mask_zelle(value: str) -> str:
    """For display to the owner in lists: enough to recognize, not enough to reuse."""
    if "@" in value:
        local, _, domain = value.partition("@")
        return f"{local[:1]}***@{domain}"
    return f"***-***-{value[-4:]}"
