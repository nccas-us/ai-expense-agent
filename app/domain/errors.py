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
