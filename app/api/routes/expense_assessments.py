import uuid
from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field

from app.api.dependencies import get_expense_assessment_service, get_principal
from app.domain.expenses.decisions import Decision, DecisionReason
from app.domain.expenses.duplicates import DuplicateSignal, DuplicateStrength
from app.domain.policies.rules import ApprovalLevel, RuleResult
from app.security.principal import Principal
from app.services.expense_assessments import AssessmentView, ExpenseAssessmentService

router = APIRouter(tags=["expense assessments"])


class RuleResultResponse(BaseModel):
    rule_id: uuid.UUID
    rule_code: str
    rule_type: str
    result: RuleResult
    reason_code: str
    message: str
    evidence: dict[str, Any]
    approval_level: ApprovalLevel | None


class PolicyResponse(BaseModel):
    policy_set_id: uuid.UUID
    name: str | None
    version: int | None
    status: RuleResult
    results: list[RuleResultResponse]


class DuplicateFindingResponse(BaseModel):
    candidate_draft_id: uuid.UUID | None = Field(
        description="Null when the other draft belongs to someone whose expenses you can't see."
    )
    strength: DuplicateStrength
    signals: list[DuplicateSignal]
    day_difference: int | None


class AssessmentResponse(BaseModel):
    assessment_id: uuid.UUID
    draft_id: uuid.UUID
    draft_version: int
    stale: bool = Field(
        description="The draft or the active policy set changed since this assessment."
    )
    decision: Decision
    reason_codes: list[DecisionReason]
    required_approvals: list[ApprovalLevel]
    policy: PolicyResponse | None = Field(description="Null when no policy set was active.")
    duplicates: list[DuplicateFindingResponse]
    evaluation_date: date
    decision_config_version: str
    duplicate_config_version: str
    created_at: datetime

    @classmethod
    def from_view(cls, view: AssessmentView) -> "AssessmentResponse":
        policy = (
            PolicyResponse(
                policy_set_id=view.policy_set_id,
                name=view.policy_set_name,
                version=view.policy_set_version,
                status=view.policy_status,
                results=[RuleResultResponse(**row.__dict__) for row in view.rule_results],
            )
            if view.policy_set_id is not None and view.policy_status is not None
            else None
        )
        return cls(
            assessment_id=view.assessment_id,
            draft_id=view.draft_id,
            draft_version=view.draft_version,
            stale=view.stale,
            decision=view.decision,
            reason_codes=view.reason_codes,
            required_approvals=view.required_approvals,
            policy=policy,
            duplicates=[DuplicateFindingResponse(**row.__dict__) for row in view.duplicates],
            evaluation_date=view.evaluation_date,
            decision_config_version=view.decision_config_version,
            duplicate_config_version=view.duplicate_config_version,
            created_at=view.created_at,
        )


@router.post(
    "/expense-drafts/{draft_id}/assessments",
    status_code=status.HTTP_201_CREATED,
    summary="Check a draft against policy and duplicates, and record the decision",
)
def assess_expense_draft(
    request: Request,
    draft_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ExpenseAssessmentService, Depends(get_expense_assessment_service)],
) -> AssessmentResponse:
    view = service.assess(
        principal, draft_id, request_id=getattr(request.state, "request_id", None)
    )
    return AssessmentResponse.from_view(view)


@router.get("/expense-drafts/{draft_id}/assessment", summary="The draft's latest assessment")
def get_latest_assessment(
    draft_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ExpenseAssessmentService, Depends(get_expense_assessment_service)],
) -> AssessmentResponse:
    return AssessmentResponse.from_view(service.latest(principal, draft_id))
