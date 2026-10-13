import uuid
from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response, status
from pydantic import BaseModel, Field

from app.api.dependencies import (
    get_claim_export_service,
    get_expense_claim_service,
    get_principal,
)
from app.api.routes.expense_assessments import AssessmentResponse
from app.domain.approvals.routing import ApprovalActionType, ApprovalRequestStatus, RejectionReason
from app.domain.expenses.claims import ClaimStatus
from app.domain.expenses.decisions import Decision, DecisionReason
from app.domain.expenses.exports import ExportJobStatus
from app.domain.policies.rules import ApprovalLevel
from app.security.principal import Principal
from app.services.claim_exports import ClaimExportService, ExportJobView
from app.services.expense_claims import (
    MAX_PAGE_SIZE,
    AuditEventView,
    ClaimView,
    ExpenseClaimService,
)

router = APIRouter(tags=["expense claims"])


class MoneyResponse(BaseModel):
    amount: str
    currency: str


class ApprovalActionResponse(BaseModel):
    action: ApprovalActionType
    actor_user_id: uuid.UUID
    reason_code: RejectionReason | None
    comment: str | None
    created_at: datetime


class ApprovalRequestResponse(BaseModel):
    approval_request_id: uuid.UUID
    submission_number: int
    sequence: int
    level: ApprovalLevel
    approver_user_id: uuid.UUID | None
    approver_role: str | None
    status: ApprovalRequestStatus
    assessment_id: uuid.UUID
    completed_by_user_id: uuid.UUID | None
    completed_at: datetime | None
    created_at: datetime
    actions: list[ApprovalActionResponse]


class ClaimAssessmentResponse(BaseModel):
    assessment_id: uuid.UUID
    decision: Decision
    reason_codes: list[DecisionReason]
    required_approvals: list[ApprovalLevel]
    policy_set_id: uuid.UUID | None


class ClaimExportResponse(BaseModel):
    export_job_id: uuid.UUID
    adapter_type: str
    status: ExportJobStatus
    external_reference: str | None
    last_error_code: str | None


class ExportJobResponse(BaseModel):
    export_job_id: uuid.UUID
    claim_id: uuid.UUID
    adapter_type: str
    status: ExportJobStatus
    attempt_count: int
    external_reference: str | None = Field(description="The target system's ID for the entry.")
    last_error_code: str | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_view(cls, view: ExportJobView) -> "ExportJobResponse":
        return cls(**view.__dict__)


class ClaimResponse(BaseModel):
    claim_id: uuid.UUID
    draft_id: uuid.UUID
    receipt_id: uuid.UUID
    employee_user_id: uuid.UUID
    status: ClaimStatus
    submission_number: int
    draft_version: int
    merchant: str
    transaction_date: date
    amount: MoneyResponse
    category_id: uuid.UUID
    business_purpose: str
    project_code: str | None
    client_name: str | None
    approval_plan: list[ApprovalLevel]
    routing_config_version: str
    assessment: ClaimAssessmentResponse | None = Field(
        description="The assessment of the latest submission (single-claim reads only)."
    )
    approvals: list[ApprovalRequestResponse] | None = Field(
        description="Every approval step of every submission, with actions (single-claim reads)."
    )
    export: ClaimExportResponse | None = Field(
        default=None, description="The latest export to accounting (single-claim reads)."
    )
    submitted_at: datetime
    decided_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_view(cls, view: ClaimView) -> "ClaimResponse":
        fields = dict(view.__dict__)
        assessment = fields.pop("assessment")
        approvals = fields.pop("approvals")
        export = fields.pop("export")
        return cls(
            **{**fields, "amount": MoneyResponse(**view.amount)},
            assessment=ClaimAssessmentResponse(**assessment.__dict__) if assessment else None,
            approvals=[
                ApprovalRequestResponse(
                    **{
                        **row.__dict__,
                        "actions": [ApprovalActionResponse(**a.__dict__) for a in row.actions],
                    }
                )
                for row in approvals
            ]
            if approvals is not None
            else None,
            export=ClaimExportResponse(**export.__dict__) if export else None,
        )


class AuditEventResponse(BaseModel):
    event_id: uuid.UUID
    action: str
    actor_type: str
    actor_id: uuid.UUID | None
    entity_type: str
    entity_id: uuid.UUID
    request_id: str | None
    metadata: dict[str, Any]
    created_at: datetime

    @classmethod
    def from_view(cls, view: AuditEventView) -> "AuditEventResponse":
        return cls(**view.__dict__)


@router.post(
    "/expense-drafts/{draft_id}/submit",
    status_code=status.HTTP_201_CREATED,
    summary="Submit a READY draft as an expense claim (idempotent)",
    responses={200: {"description": "Already submitted; the claim is returned unchanged."}},
)
def submit_expense_draft(
    request: Request,
    response: Response,
    draft_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ExpenseClaimService, Depends(get_expense_claim_service)],
) -> ClaimResponse:
    view, changed = service.submit(
        principal, draft_id, request_id=getattr(request.state, "request_id", None)
    )
    if not changed:
        response.status_code = status.HTTP_200_OK
    return ClaimResponse.from_view(view)


@router.get("/claims")
def list_claims(
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ExpenseClaimService, Depends(get_expense_claim_service)],
    claim_status: Annotated[ClaimStatus | None, Query(alias="status")] = None,
    employee_user_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> list[ClaimResponse]:
    views = service.list_claims(
        principal,
        status=claim_status,
        employee_user_id=employee_user_id,
        limit=limit,
        offset=offset,
    )
    return [ClaimResponse.from_view(view) for view in views]


@router.get("/claims/{claim_id}")
def get_claim(
    claim_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ExpenseClaimService, Depends(get_expense_claim_service)],
) -> ClaimResponse:
    return ClaimResponse.from_view(service.get(principal, claim_id))


@router.get("/claims/{claim_id}/assessment", summary="Policy and duplicate evidence of a claim")
def get_claim_assessment(
    claim_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ExpenseClaimService, Depends(get_expense_claim_service)],
) -> AssessmentResponse:
    return AssessmentResponse.from_view(service.assessment(principal, claim_id))


@router.post(
    "/claims/{claim_id}/export",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue or retry the export of an approved claim (idempotent)",
    responses={200: {"description": "Already queued or exported; returned unchanged."}},
)
def export_claim(
    request: Request,
    response: Response,
    claim_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ClaimExportService, Depends(get_claim_export_service)],
) -> ExportJobResponse:
    view, changed = service.request(
        principal, claim_id, request_id=getattr(request.state, "request_id", None)
    )
    if not changed:
        response.status_code = status.HTTP_200_OK
    return ExportJobResponse.from_view(view)


@router.get("/export-jobs/{export_job_id}")
def get_export_job(
    export_job_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ClaimExportService, Depends(get_claim_export_service)],
) -> ExportJobResponse:
    return ExportJobResponse.from_view(service.get_job(principal, export_job_id))


@router.get("/claims/{claim_id}/audit-events")
def get_claim_audit_events(
    claim_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ExpenseClaimService, Depends(get_expense_claim_service)],
) -> list[AuditEventResponse]:
    return [AuditEventResponse.from_view(v) for v in service.audit_events(principal, claim_id)]
