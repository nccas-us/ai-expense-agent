"""FastAPI dependencies. Resources live on `app.state` (set up in `create_app`) rather than
module globals, so tests can build isolated apps with their own settings."""

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.config import Settings
from app.domain.errors import AuthenticationRequired
from app.integrations.storage.base import ObjectStorage
from app.security.authentication import Authenticator
from app.security.principal import Principal
from app.services.approver_assignments import ApproverAssignmentService
from app.services.claim_exports import ClaimExportService
from app.services.expense_assessments import ExpenseAssessmentService
from app.services.expense_categories import ExpenseCategoryService
from app.services.expense_claims import ApprovalService, ExpenseClaimService
from app.services.expense_drafts import ExpenseDraftService
from app.services.policy_sets import PolicySetService
from app.services.receipts import ReceiptIntakeService, ReceiptQueryService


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


def get_principal(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    authenticator: Annotated[Authenticator, Depends(get_authenticator)],
) -> Principal:
    token = credentials.credentials.strip() if credentials is not None else ""
    principal = authenticator.authenticate(token) if token else None
    if principal is None:
        # One message for missing, malformed and unknown tokens: don't help token guessing.
        raise AuthenticationRequired("Valid bearer token required.")
    return principal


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
