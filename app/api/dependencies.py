"""FastAPI dependencies. Resources live on `app.state` (set up in `create_app`) rather than
module globals, so tests can build isolated apps with their own settings."""

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.api.cookies import session_cookie_name
from app.config import Settings
from app.domain.errors import AuthenticationRequired
from app.integrations.storage.base import ObjectStorage
from app.security.authentication import Authenticator
from app.security.oidc import OidcProvider
from app.security.principal import Principal
from app.services.approver_assignments import ApproverAssignmentService
from app.services.claim_exports import ClaimExportService
from app.services.expense_assessments import ExpenseAssessmentService
from app.services.expense_categories import ExpenseCategoryService
from app.services.expense_claims import ApprovalService, ExpenseClaimService
from app.services.expense_drafts import ExpenseDraftService
from app.services.policy_sets import PolicySetService
from app.services.receipts import ReceiptIntakeService, ReceiptQueryService
from app.services.sign_in import SignInService
from app.services.users import UserAdminService


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_engine(request: Request) -> Engine:
    engine: Engine = request.app.state.engine
    return engine


def get_db_session(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        yield session


def get_storage(request: Request) -> ObjectStorage:
    storage: ObjectStorage = request.app.state.storage
    return storage


def get_authenticator(request: Request) -> Authenticator:
    authenticator: Authenticator = request.app.state.authenticator
    return authenticator


# Declares the bearer scheme in OpenAPI so /docs offers "Authorize". auto_error=False keeps
# missing/malformed headers on our own 401 envelope instead of FastAPI's default 403.
_bearer_scheme = HTTPBearer(
    auto_error=False,
    description="Development: a token from DEV_AUTH_TOKENS, e.g. dev-employee-token (ADR-007).",
)


def get_oidc_providers(request: Request) -> dict[str, OidcProvider]:
    providers: dict[str, OidcProvider] = request.app.state.oidc_providers
    return providers


def get_sign_in_service(
    session: Annotated[Session, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    providers: Annotated[dict[str, OidcProvider], Depends(get_oidc_providers)],
) -> SignInService:
    return SignInService(session, settings, providers)


def get_user_admin_service(
    session: Annotated[Session, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> UserAdminService:
    return UserAdminService(session, settings)


def _principal_or_none(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None,
    authenticator: Authenticator,
) -> Principal | None:
    """Bearer token (development, ADR-007) or the session cookie (ADR-020). A request that
    sends a bearer token is judged on it alone, so a bad token never falls back to a cookie."""
    request.state.session_id = None
    if credentials is not None:
        token = credentials.credentials.strip()
        return authenticator.authenticate(token) if token else None
    settings: Settings = request.app.state.settings
    cookie = request.cookies.get(session_cookie_name(settings))
    if not cookie:
        return None
    with request.app.state.session_factory() as session:
        found = SignInService(session, settings, {}).principal_for_session(cookie)
    if found is None:
        return None
    principal, session_id = found
    request.state.session_id = session_id
    return principal


def get_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    authenticator: Annotated[Authenticator, Depends(get_authenticator)],
) -> Principal:
    principal = _principal_or_none(request, credentials, authenticator)
    if principal is None:
        # One message for missing, malformed, unknown and expired credentials.
        raise AuthenticationRequired("Sign in required.")
    return principal


def get_optional_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    authenticator: Annotated[Authenticator, Depends(get_authenticator)],
) -> Principal | None:
    return _principal_or_none(request, credentials, authenticator)


def get_receipt_intake_service(
    session: Annotated[Session, Depends(get_db_session)],
    storage: Annotated[ObjectStorage, Depends(get_storage)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ReceiptIntakeService:
    return ReceiptIntakeService(session, storage, settings.max_upload_bytes)


def get_receipt_query_service(
    session: Annotated[Session, Depends(get_db_session)],
    storage: Annotated[ObjectStorage, Depends(get_storage)],
) -> ReceiptQueryService:
    return ReceiptQueryService(session, storage)


def get_expense_draft_service(
    session: Annotated[Session, Depends(get_db_session)],
) -> ExpenseDraftService:
    return ExpenseDraftService(session)


def get_expense_category_service(
    session: Annotated[Session, Depends(get_db_session)],
) -> ExpenseCategoryService:
    return ExpenseCategoryService(session)


def get_policy_set_service(
    session: Annotated[Session, Depends(get_db_session)],
) -> PolicySetService:
    return PolicySetService(session)


def get_expense_assessment_service(
    session: Annotated[Session, Depends(get_db_session)],
) -> ExpenseAssessmentService:
    return ExpenseAssessmentService(session)


def get_expense_claim_service(
    session: Annotated[Session, Depends(get_db_session)],
) -> ExpenseClaimService:
    return ExpenseClaimService(session)


def _export_adapter(settings: Settings) -> str | None:
    return None if settings.export_adapter == "none" else settings.export_adapter


def get_approval_service(
    session: Annotated[Session, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ApprovalService:
    return ApprovalService(session, export_adapter=_export_adapter(settings))


def get_claim_export_service(
    session: Annotated[Session, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ClaimExportService:
    return ClaimExportService(session, _export_adapter(settings))


def get_approver_assignment_service(
    session: Annotated[Session, Depends(get_db_session)],
) -> ApproverAssignmentService:
    return ApproverAssignmentService(session)
