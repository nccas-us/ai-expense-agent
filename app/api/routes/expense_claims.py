"""Expense reports (claims): assemble, submit, read, export (ADR-015, ADR-016, ADR-019)."""

import uuid
from datetime import date, datetime
from typing import Annotated, Any, Self

from fastapi import APIRouter, Depends, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.api.dependencies import (
    get_claim_export_service,
    get_expense_claim_service,
    get_principal,
)
from app.api.routes.expense_assessments import AssessmentResponse
from app.domain.approvals.routing import ApprovalActionType, ApprovalRequestStatus, RejectionReason
from app.domain.errors import InvalidInput
from app.domain.expenses.claims import ClaimStatus
from app.domain.expenses.decisions import Decision, DecisionReason
from app.domain.expenses.drafts import DraftStatus
from app.domain.expenses.exports import ExportJobStatus
from app.domain.expenses.reimbursement import (
    Reimbursement,
    ReimbursementError,
    ReimbursementMethod,
    validated,
)
from app.domain.policies.rules import ApprovalLevel
from app.security.principal import Principal
from app.services.claim_exports import ClaimExportService, ExportJobView
from app.services.expense_claims import (
    MAX_PAGE_SIZE,
    UNSET,
    AuditEventView,
    ClaimView,
    ExpenseClaimService,
)

router = APIRouter(tags=["expense reports"])

_Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
_Text = Annotated[str, StringConstraints(max_length=254)]


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


class MoneyResponse(BaseModel):
    amount: str
    currency: str


class AddressBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line1: _Text
    line2: _Text | None = None
    city: _Text
    state: Annotated[str, StringConstraints(max_length=2)]
    postal_code: Annotated[str, StringConstraints(max_length=10)]


class ReimbursementBody(BaseModel):
    """`ZELLE` needs `zelle_account` (email or US mobile number); `CHECK` needs
    `check_payable_to` and a US `mailing_address`."""

    model_config = ConfigDict(extra="forbid")

    method: ReimbursementMethod
    zelle_account: _Text | None = None
    check_payable_to: _Text | None = None
    mailing_address: AddressBody | None = None

    def to_domain(self) -> Reimbursement:
        address = self.mailing_address
        try:
            return validated(
                self.method,
                zelle_account=self.zelle_account,
                check_payable_to=self.check_payable_to,
                line1=address.line1 if address else None,
                line2=address.line2 if address else None,
                city=address.city if address else None,
                state=address.state if address else None,
                postal_code=address.postal_code if address else None,
            )
        except ReimbursementError as error:
            # The field name only: the submitted value is personal data, never echoed.
            raise InvalidInput(str(error), details={"field": error.field}) from None


class ReportCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: _Title
    reimbursement: ReimbursementBody | None = None


class ReportPatchBody(BaseModel):
    """Only the fields present change; `reimbursement: null` clears it."""

    model_config = ConfigDict(extra="forbid")

    title: _Title | None = None
    reimbursement: ReimbursementBody | None = None

    @model_validator(mode="after")
    def _title_not_null(self) -> Self:
        if "title" in self.model_fields_set and self.title is None:
            raise ValueError("title cannot be null")
        return self


class ItemBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft_id: uuid.UUID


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
    completed_by_user_id: uuid.UUID | None
    completed_at: datetime | None
    created_at: datetime
    actions: list[ApprovalActionResponse]


class ClaimExportResponse(BaseModel):
    export_job_id: uuid.UUID
    adapter_type: str
    status: ExportJobStatus
    external_reference: str | None
    last_error_code: str | None


class AddressResponse(BaseModel):
    line1: str
    line2: str | None
    city: str
    state: str
    postal_code: str


class ReimbursementResponse(BaseModel):
    method: ReimbursementMethod | None
    zelle_account: str | None
    check_payable_to: str | None
    check_address: AddressResponse | None
    details_visible: bool = Field(
        description="False for approvers and auditors: they see the method, not the details."
    )


class ClaimItemResponse(BaseModel):
    draft_id: uuid.UUID
    receipt_id: uuid.UUID
    position: int
    merchant: str | None
    transaction_date: date | None
    amount: MoneyResponse | None
    category_id: uuid.UUID | None
    business_purpose: str | None
    project_code: str | None
    client_name: str | None
    draft_status: DraftStatus
    decision: Decision | None
    reason_codes: list[DecisionReason]
    assessment_id: uuid.UUID | None


class ClaimResponse(BaseModel):
    claim_id: uuid.UUID
    employee_user_id: uuid.UUID
    title: str
    status: ClaimStatus
    submission_number: int
    reimbursement: ReimbursementResponse
    total: MoneyResponse | None
    item_count: int
    decision: Decision | None
    approval_plan: list[ApprovalLevel]
    routing_config_version: str | None
    items: list[ClaimItemResponse]
    approvals: list[ApprovalRequestResponse] | None = Field(
        description="Every approval step of every submission (single-report reads only)."
    )
    export: ClaimExportResponse | None = Field(
        default=None, description="The latest export to accounting (single-report reads)."
    )
    submitted_at: datetime | None
    decided_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_view(cls, view: ClaimView) -> "ClaimResponse":
        r = view.reimbursement
        return cls(
            claim_id=view.claim_id,
            employee_user_id=view.employee_user_id,
            title=view.title,
            status=view.status,
            submission_number=view.submission_number,
            reimbursement=ReimbursementResponse(
                method=r.method,
                zelle_account=r.zelle_account,
                check_payable_to=r.check_payable_to,
                check_address=AddressResponse(**r.check_address.__dict__)
                if r.check_address
                else None,
                details_visible=r.details_visible,
            ),
            total=MoneyResponse(**view.total) if view.total else None,
            item_count=view.item_count,
            decision=view.decision,
            approval_plan=view.approval_plan,
            routing_config_version=view.routing_config_version,
            items=[
                ClaimItemResponse(
                    **{
                        **item.__dict__,
                        "amount": MoneyResponse(**item.amount) if item.amount else None,
                    }
                )
                for item in view.items
            ],
            approvals=[
                ApprovalRequestResponse(
                    **{
                        **row.__dict__,
                        "actions": [ApprovalActionResponse(**a.__dict__) for a in row.actions],
                    }
                )
                for row in view.approvals
            ]
            if view.approvals is not None
            else None,
            export=ClaimExportResponse(**view.export.__dict__) if view.export else None,
            submitted_at=view.submitted_at,
            decided_at=view.decided_at,
            created_at=view.created_at,
            updated_at=view.updated_at,
        )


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


Service = Annotated[ExpenseClaimService, Depends(get_expense_claim_service)]
Exports = Annotated[ClaimExportService, Depends(get_claim_export_service)]
Caller = Annotated[Principal, Depends(get_principal)]


@router.post("/claims", status_code=status.HTTP_201_CREATED, summary="Start an expense report")
def create_report(
    request: Request, body: ReportCreateBody, principal: Caller, service: Service
) -> ClaimResponse:
    view = service.create(
        principal,
        title=body.title,
        reimbursement=body.reimbursement.to_domain() if body.reimbursement else None,
        request_id=_request_id(request),
    )
    return ClaimResponse.from_view(view)


@router.patch("/claims/{claim_id}", summary="Change a report's title or reimbursement")
def update_report(
    request: Request,
    claim_id: uuid.UUID,
    body: ReportPatchBody,
    principal: Caller,
    service: Service,
) -> ClaimResponse:
    given = body.model_fields_set
    view = service.update(
        principal,
        claim_id,
        title=body.title if "title" in given and body.title is not None else UNSET,
        reimbursement=(body.reimbursement.to_domain() if body.reimbursement else None)
        if "reimbursement" in given
        else UNSET,
        request_id=_request_id(request),
    )
    return ClaimResponse.from_view(view)


@router.delete(
    "/claims/{claim_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a report that was never submitted",
)
def delete_report(
    request: Request, claim_id: uuid.UUID, principal: Caller, service: Service
) -> Response:
    service.delete(principal, claim_id, request_id=_request_id(request))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/claims/{claim_id}/items", summary="Add an expense to a report")
def add_item(
    request: Request, claim_id: uuid.UUID, body: ItemBody, principal: Caller, service: Service
) -> ClaimResponse:
    view = service.add_item(principal, claim_id, body.draft_id, request_id=_request_id(request))
    return ClaimResponse.from_view(view)


@router.delete("/claims/{claim_id}/items/{draft_id}", summary="Remove an expense from a report")
def remove_item(
    request: Request,
    claim_id: uuid.UUID,
    draft_id: uuid.UUID,
    principal: Caller,
    service: Service,
) -> ClaimResponse:
    view = service.remove_item(principal, claim_id, draft_id, request_id=_request_id(request))
    return ClaimResponse.from_view(view)


@router.post(
    "/claims/{claim_id}/submit",
    status_code=status.HTTP_201_CREATED,
    summary="Submit the whole report for approval (idempotent)",
    responses={200: {"description": "Already submitted; the report is returned unchanged."}},
)
def submit_report(
    request: Request,
    response: Response,
    claim_id: uuid.UUID,
    principal: Caller,
    service: Service,
) -> ClaimResponse:
    view, changed = service.submit(principal, claim_id, request_id=_request_id(request))
    if not changed:
        response.status_code = status.HTTP_200_OK
    return ClaimResponse.from_view(view)


@router.get("/claims")
def list_claims(
    principal: Caller,
    service: Service,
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
def get_claim(claim_id: uuid.UUID, principal: Caller, service: Service) -> ClaimResponse:
    return ClaimResponse.from_view(service.get(principal, claim_id))


@router.get(
    "/claims/{claim_id}/items/{draft_id}/assessment",
    summary="Policy and duplicate evidence for one expense of a report",
)
def get_item_assessment(
    claim_id: uuid.UUID, draft_id: uuid.UUID, principal: Caller, service: Service
) -> AssessmentResponse:
    return AssessmentResponse.from_view(service.item_assessment(principal, claim_id, draft_id))


@router.post(
    "/claims/{claim_id}/export",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue or retry the export of an approved report (idempotent)",
    responses={200: {"description": "Already queued or exported; returned unchanged."}},
)
def export_claim(
    request: Request,
    response: Response,
    claim_id: uuid.UUID,
    principal: Caller,
    exports: Exports,
) -> ExportJobResponse:
    view, changed = exports.request(principal, claim_id, request_id=_request_id(request))
    if not changed:
        response.status_code = status.HTTP_200_OK
    return ExportJobResponse.from_view(view)


@router.get("/export-jobs/{export_job_id}")
def get_export_job(
    export_job_id: uuid.UUID, principal: Caller, exports: Exports
) -> ExportJobResponse:
    return ExportJobResponse.from_view(exports.get_job(principal, export_job_id))


@router.get("/claims/{claim_id}/audit-events")
def get_claim_audit_events(
    claim_id: uuid.UUID, principal: Caller, service: Service
) -> list[AuditEventResponse]:
    return [AuditEventResponse.from_view(v) for v in service.audit_events(principal, claim_id)]
