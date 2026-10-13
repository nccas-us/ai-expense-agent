import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.api.dependencies import get_policy_set_service, get_principal
from app.domain.policies.rules import MAX_RULES_PER_SET, PolicyRuleConfig
from app.domain.policies.sets import PolicySetStatus
from app.security.principal import Principal
from app.services.policy_sets import PolicySetService, PolicySetView, ValidationReport

router = APIRouter(tags=["policy sets"])


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


class PolicySetCreateBody(BaseModel):
    """A complete policy version. Creating a set with an existing name makes its next version;
    the new set starts as DRAFT and changes nothing until activated."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] | None = (
        None
    )
    rules: Annotated[list[PolicyRuleConfig], Field(min_length=1, max_length=MAX_RULES_PER_SET)]


class PolicyRuleResponse(BaseModel):
    rule_id: uuid.UUID
    position: int
    rule_code: str
    rule_type: str
    configuration: dict[str, Any]


class PolicySetResponse(BaseModel):
    policy_set_id: uuid.UUID
    name: str
    version: int
    description: str | None
    status: PolicySetStatus
    rule_count: int
    created_by_user_id: uuid.UUID
    activated_at: datetime | None
    retired_at: datetime | None
    created_at: datetime
    rules: list[PolicyRuleResponse] | None = Field(
        default=None, description="Present on single-set responses only."
    )

    @classmethod
    def from_view(cls, view: PolicySetView) -> "PolicySetResponse":
        fields = dict(view.__dict__)
        rules = fields.pop("rules")
        return cls(
            **fields,
            rules=[PolicyRuleResponse(**rule.__dict__) for rule in rules]
            if rules is not None
            else None,
        )


class ValidationProblemResponse(BaseModel):
    rule_code: str
    code: str
    message: str


class ValidationReportResponse(BaseModel):
    valid: bool
    errors: list[ValidationProblemResponse]

    @classmethod
    def from_report(cls, report: ValidationReport) -> "ValidationReportResponse":
        return cls(
            valid=report.valid,
            errors=[ValidationProblemResponse(**problem.__dict__) for problem in report.problems],
        )


@router.get("/policy-sets")
def list_policy_sets(
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[PolicySetService, Depends(get_policy_set_service)],
) -> list[PolicySetResponse]:
    return [PolicySetResponse.from_view(view) for view in service.list(principal)]


@router.post("/policy-sets", status_code=status.HTTP_201_CREATED)
def create_policy_set(
    request: Request,
    body: PolicySetCreateBody,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[PolicySetService, Depends(get_policy_set_service)],
) -> PolicySetResponse:
    view = service.create(
        principal,
        name=body.name,
        description=body.description or None,
        rules=body.rules,
        request_id=_request_id(request),
    )
    return PolicySetResponse.from_view(view)


@router.get("/policy-sets/{policy_set_id}")
def get_policy_set(
    policy_set_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[PolicySetService, Depends(get_policy_set_service)],
) -> PolicySetResponse:
    return PolicySetResponse.from_view(service.get(principal, policy_set_id))


@router.post("/policy-sets/{policy_set_id}/validate", summary="Check a policy set can activate")
def validate_policy_set(
    policy_set_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[PolicySetService, Depends(get_policy_set_service)],
) -> ValidationReportResponse:
    return ValidationReportResponse.from_report(service.validate(principal, policy_set_id))


@router.post("/policy-sets/{policy_set_id}/activate")
def activate_policy_set(
    request: Request,
    policy_set_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[PolicySetService, Depends(get_policy_set_service)],
) -> PolicySetResponse:
    view = service.activate(principal, policy_set_id, request_id=_request_id(request))
    return PolicySetResponse.from_view(view)
