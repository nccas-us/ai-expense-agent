import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator

from app.api.dependencies import (
    get_approval_service,
    get_approver_assignment_service,
    get_principal,
)
from app.api.routes.expense_claims import ClaimResponse, MoneyResponse
from app.domain.approvals.routing import ApprovalActionType, RejectionReason
from app.domain.expenses.decisions import Decision
from app.domain.policies.rules import ApprovalLevel
from app.security.principal import Principal
from app.security.redaction import redact_card_numbers
from app.services.approver_assignments import ApproverAssignmentService, ApproverAssignmentView
from app.services.expense_claims import MAX_PAGE_SIZE, ApprovalService

router = APIRouter(tags=["approvals"])

_Comment = Annotated[str, StringConstraints(max_length=1000)]


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def _clean(value: str | None) -> str | None:
    """Collapse whitespace, empty becomes null, card-number-length digit runs are masked."""
    if value is None:
        return None
    collapsed = " ".join(value.split())
    return redact_card_numbers(collapsed) if collapsed else None


class ApproveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    comment: _Comment | None = None

    @field_validator("comment")
    @classmethod
    def _text(cls, value: str | None) -> str | None:
        return _clean(value)


class RejectBody(ApproveBody):
    reason_code: RejectionReason


class RequestInfoBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Annotated[str, StringConstraints(min_length=1, max_length=1000)]

    @field_validator("question")
    @classmethod
    def _text(cls, value: str) -> str:
        cleaned = _clean(value)
        if cleaned is None:
            raise ValueError("question must not be blank")
        return cleaned


class InboxItemResponse(BaseModel):
    approval_request_id: uuid.UUID
    claim_id: uuid.UUID
    level: ApprovalLevel
    submission_number: int
    sequence: int
    requested_at: datetime
    employee_user_id: uuid.UUID
    title: str
    total: MoneyResponse | None
    item_count: int
    decision: Decision | None


class AssignmentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approver_user_id: uuid.UUID


class AssignmentResponse(BaseModel):
    employee_user_id: uuid.UUID
    approver_user_id: uuid.UUID
    updated_by_user_id: uuid.UUID
    created_at: datetime
    updated_at: datetime
    reassigned_request_count: int

    @classmethod
    def from_view(cls, view: ApproverAssignmentView) -> "AssignmentResponse":
        return cls(**view.__dict__)


@router.get("/approvals/inbox", summary="Approval steps waiting for the caller")
def approval_inbox(
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ApprovalService, Depends(get_approval_service)],
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
) -> list[InboxItemResponse]:
    return [
        InboxItemResponse(
            **{**item.__dict__, "total": MoneyResponse(**item.total) if item.total else None}
        )
        for item in service.inbox(principal, limit=limit)
    ]


@router.post("/approval-requests/{approval_request_id}/approve")
def approve(
    request: Request,
    approval_request_id: uuid.UUID,
    body: ApproveBody,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ApprovalService, Depends(get_approval_service)],
) -> ClaimResponse:
    view = service.act(
        principal,
        approval_request_id,
        ApprovalActionType.APPROVE,
        comment=body.comment,
        reason_code=None,
        request_id=_request_id(request),
    )
    return ClaimResponse.from_view(view)


@router.post("/approval-requests/{approval_request_id}/reject")
def reject(
    request: Request,
    approval_request_id: uuid.UUID,
    body: RejectBody,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ApprovalService, Depends(get_approval_service)],
) -> ClaimResponse:
    view = service.act(
        principal,
        approval_request_id,
        ApprovalActionType.REJECT,
        comment=body.comment,
        reason_code=body.reason_code,
        request_id=_request_id(request),
    )
    return ClaimResponse.from_view(view)


@router.post("/approval-requests/{approval_request_id}/request-info")
def request_info(
    request: Request,
    approval_request_id: uuid.UUID,
    body: RequestInfoBody,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ApprovalService, Depends(get_approval_service)],
) -> ClaimResponse:
    view = service.act(
        principal,
        approval_request_id,
        ApprovalActionType.REQUEST_INFO,
        comment=body.question,
        reason_code=None,
        request_id=_request_id(request),
    )
    return ClaimResponse.from_view(view)


@router.get("/approver-assignments")
def list_approver_assignments(
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ApproverAssignmentService, Depends(get_approver_assignment_service)],
) -> list[AssignmentResponse]:
    return [AssignmentResponse.from_view(view) for view in service.list(principal)]


@router.put(
    "/approver-assignments/{employee_user_id}",
    summary="Set who approves an employee's claims; open manager steps move to them",
)
def set_approver_assignment(
    request: Request,
    employee_user_id: uuid.UUID,
    body: AssignmentBody,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ApproverAssignmentService, Depends(get_approver_assignment_service)],
) -> AssignmentResponse:
    view = service.set(
        principal, employee_user_id, body.approver_user_id, request_id=_request_id(request)
    )
    return AssignmentResponse.from_view(view)


@router.delete("/approver-assignments/{employee_user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_approver_assignment(
    request: Request,
    employee_user_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ApproverAssignmentService, Depends(get_approver_assignment_service)],
) -> Response:
    service.remove(principal, employee_user_id, request_id=_request_id(request))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
