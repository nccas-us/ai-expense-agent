"""Maps errors to the API_SPEC §2 envelope: {"error": {code, message, details, request_id}}."""

from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.domain.errors import (
    ApproverNotConfigured,
    AssessmentNotAvailable,
    AuthenticationRequired,
    AuthorizationError,
    CategoryCodeExists,
    DomainError,
    DraftInAnotherReport,
    DraftLocked,
    DraftNotReady,
    EmptyReceipt,
    ExportNotConfigured,
    ExtractionNotAvailable,
    IdempotencyKeyReused,
    InvalidCategory,
    InvalidCredentials,
    InvalidInput,
    InvalidStateTransition,
    LastAdmin,
    LinkInvalid,
    MerchantMappingExists,
    NotFound,
    PolicySetInvalid,
    ReceiptTooLarge,
    ReimbursementRequired,
    ReportCurrencyMixed,
    ReportEmpty,
    ReportLocked,
    SignInFailed,
    StorageUnavailable,
    UnsupportedReceiptType,
    UserExists,
)

_STATUS_BY_ERROR: dict[type[DomainError], int] = {
    InvalidInput: status.HTTP_422_UNPROCESSABLE_CONTENT,
    EmptyReceipt: status.HTTP_422_UNPROCESSABLE_CONTENT,
    InvalidCategory: status.HTTP_422_UNPROCESSABLE_CONTENT,
    PolicySetInvalid: status.HTTP_422_UNPROCESSABLE_CONTENT,
    DraftNotReady: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ApproverNotConfigured: status.HTTP_422_UNPROCESSABLE_CONTENT,
    DraftLocked: status.HTTP_409_CONFLICT,
    InvalidStateTransition: status.HTTP_409_CONFLICT,
    ExportNotConfigured: status.HTTP_409_CONFLICT,
    ReportLocked: status.HTTP_409_CONFLICT,
    DraftInAnotherReport: status.HTTP_409_CONFLICT,
    ReportEmpty: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ReimbursementRequired: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ReportCurrencyMixed: status.HTTP_422_UNPROCESSABLE_CONTENT,
    AuthenticationRequired: status.HTTP_401_UNAUTHORIZED,
    InvalidCredentials: status.HTTP_401_UNAUTHORIZED,
    SignInFailed: status.HTTP_401_UNAUTHORIZED,
    LinkInvalid: status.HTTP_410_GONE,
    UserExists: status.HTTP_409_CONFLICT,
    LastAdmin: status.HTTP_409_CONFLICT,
    AuthorizationError: status.HTTP_403_FORBIDDEN,
    NotFound: status.HTTP_404_NOT_FOUND,
    ExtractionNotAvailable: status.HTTP_404_NOT_FOUND,
    AssessmentNotAvailable: status.HTTP_404_NOT_FOUND,
    UnsupportedReceiptType: status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
    ReceiptTooLarge: status.HTTP_413_CONTENT_TOO_LARGE,
    IdempotencyKeyReused: status.HTTP_409_CONFLICT,
    CategoryCodeExists: status.HTTP_409_CONFLICT,
    MerchantMappingExists: status.HTTP_409_CONFLICT,
    StorageUnavailable: status.HTTP_503_SERVICE_UNAVAILABLE,
}

_CODE_BY_HTTP_STATUS = {
    status.HTTP_404_NOT_FOUND: "NOT_FOUND",
    status.HTTP_405_METHOD_NOT_ALLOWED: "METHOD_NOT_ALLOWED",
}


def error_body(
    request: Request, code: str, message: str, details: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details or {},
            "request_id": getattr(request.state, "request_id", None),
        }
    }


async def _domain_error_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, DomainError):  # registered only for this type
        raise exc
    status_code = next(
        (code for cls, code in _STATUS_BY_ERROR.items() if isinstance(exc, cls)),
        status.HTTP_500_INTERNAL_SERVER_ERROR,
    )
    headers = {"WWW-Authenticate": "Bearer"} if isinstance(exc, AuthenticationRequired) else None
    return JSONResponse(
        error_body(request, exc.code, exc.message, exc.details),
        status_code=status_code,
        headers=headers,
    )


async def _validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestValidationError):  # registered only for this type
        raise exc
    # Drop "input" (and "ctx") from Pydantic's error entries: they echo submitted values, which
    # may be sensitive, back to the client and into anything that logs responses.
    errors = [
        {"loc": list(e.get("loc", ())), "msg": e.get("msg"), "type": e.get("type")}
        for e in exc.errors()
    ]
    return JSONResponse(
        error_body(request, "VALIDATION_ERROR", "Request validation failed.", {"errors": errors}),
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
    )


async def _http_error_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, StarletteHTTPException):  # registered only for this type
        raise exc
    code = _CODE_BY_HTTP_STATUS.get(exc.status_code, "HTTP_ERROR")
    return JSONResponse(
        error_body(request, code, str(exc.detail)),
        status_code=exc.status_code,
        headers=exc.headers,
    )


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(DomainError, _domain_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_error_handler)
