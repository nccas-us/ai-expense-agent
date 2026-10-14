"""Typed application errors. Each carries a stable machine-readable `code`; the API layer maps
codes to HTTP statuses (app/api/errors.py) so domain code never depends on HTTP."""

from collections.abc import Mapping
from typing import ClassVar


class DomainError(Exception):
    code: ClassVar[str] = "INTERNAL_ERROR"

    def __init__(self, message: str, *, details: Mapping[str, object] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, object] = dict(details or {})


class InvalidInput(DomainError):
    code = "VALIDATION_ERROR"


class AuthenticationRequired(DomainError):
    code = "AUTHENTICATION_REQUIRED"


class AuthorizationError(DomainError):
    code = "FORBIDDEN"


class NotFound(DomainError):
    code = "NOT_FOUND"


class UnsupportedReceiptType(DomainError):
    code = "UNSUPPORTED_RECEIPT_TYPE"


class ReceiptTooLarge(DomainError):
    code = "RECEIPT_TOO_LARGE"


class EmptyReceipt(DomainError):
    code = "EMPTY_RECEIPT"


class IdempotencyKeyReused(DomainError):
    code = "IDEMPOTENCY_KEY_REUSED"


class StorageUnavailable(DomainError):
    code = "STORAGE_UNAVAILABLE"


class ExtractionNotAvailable(DomainError):
    code = "EXTRACTION_NOT_AVAILABLE"


class ReceiptNotProcessable(DomainError):
    """The artifact can't be sent for extraction (e.g. over a provider's size limit).
    Retrying won't help."""

    code = "RECEIPT_NOT_PROCESSABLE"


class AIProviderUnavailable(DomainError):
    """Transient provider failure (network, timeout, rate limit, 5xx). Retryable."""

    code = "AI_PROVIDER_UNAVAILABLE"


class AIProviderError(DomainError):
    """Provider rejected the request (auth, bad request, configuration). Not retryable."""

    code = "AI_PROVIDER_ERROR"


class AIOutputInvalid(DomainError):
    """Model output failed schema validation or was incomplete. Retryable a bounded number of
    times. `details` never contains the output itself."""

    code = "AI_OUTPUT_INVALID"


class CategoryCodeExists(DomainError):
    code = "CATEGORY_CODE_EXISTS"


class MerchantMappingExists(DomainError):
    code = "MERCHANT_MAPPING_EXISTS"


class InvalidCategory(DomainError):
    """The category doesn't exist in the caller's organization, or is inactive."""

    code = "INVALID_CATEGORY"


class PolicySetInvalid(DomainError):
    """The policy set can't be activated as it stands (e.g. it references unknown categories).
    `details.errors` lists each problem."""

    code = "POLICY_SET_INVALID"


class AssessmentNotAvailable(DomainError):
    """The draft is visible to the caller but has never been assessed."""

    code = "ASSESSMENT_NOT_AVAILABLE"


class DraftNotReady(DomainError):
    """Only a READY draft can be submitted. `details.issue_codes` says what's missing."""

    code = "DRAFT_NOT_READY"


class DraftLocked(DomainError):
    """The draft's claim is awaiting approval or decided; it can only change after an
    approver asks for more information."""

    code = "DRAFT_LOCKED"


class ApproverNotConfigured(DomainError):
    """No approver is assigned to the employee, so the claim can't be routed."""

    code = "APPROVER_NOT_CONFIGURED"


class InvalidStateTransition(DomainError):
    code = "INVALID_STATE_TRANSITION"


class ReportEmpty(DomainError):
    code = "REPORT_EMPTY"


class ReimbursementRequired(DomainError):
    """The report has no reimbursement method (Zelle or check) yet."""

    code = "REIMBURSEMENT_REQUIRED"


class ReportCurrencyMixed(DomainError):
    """A report is reimbursed and exported in one currency."""

    code = "REPORT_CURRENCY_MIXED"


class ReportLocked(DomainError):
    """The report is pending or decided; it changes again only after an approver's question."""

    code = "REPORT_LOCKED"


class DraftInAnotherReport(DomainError):
    code = "DRAFT_IN_ANOTHER_REPORT"


class ExportNotConfigured(DomainError):
    """EXPORT_ADAPTER=none: this deployment exports nothing."""

    code = "EXPORT_NOT_CONFIGURED"


class InvalidCredentials(DomainError):
    """Wrong email or password, or a locked or inactive account: one answer for all, so a
    response never reveals which emails have accounts."""

    code = "INVALID_CREDENTIALS"


class LinkInvalid(DomainError):
    """An invitation or password-reset link that is unknown, used, revoked or expired."""

    code = "LINK_INVALID"


class UserExists(DomainError):
    code = "USER_EXISTS"


class LastAdmin(DomainError):
    """The change would leave the organization without an active admin, or lock the caller
    out of their own admin rights."""

    code = "LAST_ADMIN"


class SignInFailed(DomainError):
    """A third-party sign-in that can't complete; `reason` is a stable code for the UI."""

    code = "SIGN_IN_FAILED"

    def __init__(self, reason: str, message: str = "Sign-in failed.") -> None:
        super().__init__(message, details={"reason": reason})
        self.reason = reason
