import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.api.dependencies import get_expense_draft_service, get_principal
from app.domain.expenses.categories import CategorySource, RecommendationSource
from app.domain.expenses.claims import ClaimStatus
from app.domain.expenses.drafts import DraftStatus
from app.domain.money import Money, is_iso_currency
from app.domain.processing.jobs import JobStatus
from app.security.principal import Principal
from app.security.redaction import redact_card_numbers
from app.services.expense_drafts import (
    UNSET,
    DraftUpdate,
    DraftView,
    ExpenseDraftService,
    RecommendationView,
)

router = APIRouter(tags=["expense drafts"])

# Same bounds as extracted amounts (12 integer digits, 4 decimals); a string, never a float.
_AMOUNT_PATTERN = r"^-?\d{1,12}(\.\d{1,4})?$"


class MoneyBody(BaseModel):
    amount: Annotated[str, StringConstraints(pattern=_AMOUNT_PATTERN)]
    currency: str

    @field_validator("currency")
    @classmethod
    def _iso(cls, value: str) -> str:
        if not is_iso_currency(value):
            raise ValueError("currency must be an ISO-4217 code")
        return value

    def to_domain(self) -> Money:
        return Money(Decimal(self.amount), self.currency)


def _clean(value: str | None) -> str | None:
    """Collapse whitespace; empty becomes null. Card-number-length digit runs are masked: they
    have no business in a merchant or purpose field and must not be stored (SECURITY.md §5)."""
    if value is None:
        return None
    collapsed = " ".join(value.split())
    return redact_card_numbers(collapsed) if collapsed else None


class DraftPatchBody(BaseModel):
    """Only the fields present are changed; `null` clears a field. Sending a prefilled value
    unchanged confirms it."""

    model_config = ConfigDict(extra="forbid")

    merchant: Annotated[str, StringConstraints(max_length=200)] | None = None
    transaction_date: date | None = None
    amount: MoneyBody | None = None
    category_id: uuid.UUID | None = None
    business_purpose: Annotated[str, StringConstraints(max_length=500)] | None = None
    project_code: Annotated[str, StringConstraints(max_length=64)] | None = None
    client_name: Annotated[str, StringConstraints(max_length=200)] | None = None

    @field_validator("merchant", "business_purpose", "project_code", "client_name")
    @classmethod
    def _text(cls, value: str | None) -> str | None:
        return _clean(value)

    def to_update(self) -> DraftUpdate:
        given = self.model_fields_set
        return DraftUpdate(
            merchant=self.merchant if "merchant" in given else UNSET,
            transaction_date=self.transaction_date if "transaction_date" in given else UNSET,
            amount=(self.amount.to_domain() if self.amount else None)
            if "amount" in given
            else UNSET,
            category_id=self.category_id if "category_id" in given else UNSET,
            business_purpose=self.business_purpose if "business_purpose" in given else UNSET,
            project_code=self.project_code if "project_code" in given else UNSET,
            client_name=self.client_name if "client_name" in given else UNSET,
        )


class MoneyResponse(BaseModel):
    amount: str
    currency: str


class DraftIssueResponse(BaseModel):
    code: str
    field: str | None
    details: dict[str, Any]


class CategoryRecommendationResponse(BaseModel):
    recommendation_id: uuid.UUID
    source: RecommendationSource
    category_id: uuid.UUID | None
    confidence: float | None
    rationale: str | None
    applied: bool
    draft_version: int
    provider: str | None
    model: str | None
    prompt_version: str | None
    created_at: datetime

    @classmethod
    def from_view(cls, view: RecommendationView) -> "CategoryRecommendationResponse":
        return cls(**view.__dict__)


class ExpenseDraftResponse(BaseModel):
    draft_id: uuid.UUID
    receipt_id: uuid.UUID
    extraction_id: uuid.UUID
    employee_user_id: uuid.UUID
    status: DraftStatus
    version: int
    merchant: str | None
    transaction_date: date | None
    amount: MoneyResponse | None
    category_id: uuid.UUID | None
    category_source: CategorySource | None
    business_purpose: str | None
    project_code: str | None
    client_name: str | None
    field_sources: dict[str, str] = Field(
        description="Per prefilled field: EXTRACTION (as read by the model) or EMPLOYEE."
    )
    issues: list[DraftIssueResponse]
    validation_config_version: str
    category_recommendation: CategoryRecommendationResponse | None
    categorization_status: JobStatus | None
    claim_id: uuid.UUID | None
    claim_status: ClaimStatus | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_view(cls, view: DraftView) -> "ExpenseDraftResponse":
        return cls(
            draft_id=view.draft_id,
            receipt_id=view.receipt_id,
            extraction_id=view.extraction_id,
            employee_user_id=view.employee_user_id,
            status=view.status,
            version=view.version,
            merchant=view.merchant,
            transaction_date=view.transaction_date,
            amount=MoneyResponse(**view.amount) if view.amount else None,
            category_id=view.category_id,
            category_source=view.category_source,
            business_purpose=view.business_purpose,
            project_code=view.project_code,
            client_name=view.client_name,
            field_sources=view.field_sources,
            issues=[DraftIssueResponse(**issue) for issue in view.issues],
            validation_config_version=view.validation_config_version,
            category_recommendation=CategoryRecommendationResponse.from_view(
                view.category_recommendation
            )
            if view.category_recommendation
            else None,
            categorization_status=view.categorization_status,
            claim_id=view.claim_id,
            claim_status=view.claim_status,
            created_at=view.created_at,
            updated_at=view.updated_at,
        )


@router.get("/expense-drafts", summary="List expense drafts, newest first")
def list_expense_drafts(
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ExpenseDraftService, Depends(get_expense_draft_service)],
    employee_user_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> list[ExpenseDraftResponse]:
    views = service.list_drafts(
        principal, employee_user_id=employee_user_id, limit=limit, offset=offset
    )
    return [ExpenseDraftResponse.from_view(view) for view in views]


@router.get("/expense-drafts/{draft_id}")
def get_expense_draft(
    draft_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ExpenseDraftService, Depends(get_expense_draft_service)],
) -> ExpenseDraftResponse:
    return ExpenseDraftResponse.from_view(service.get(principal, draft_id))


@router.patch("/expense-drafts/{draft_id}", summary="Correct or complete an expense draft")
def update_expense_draft(
    request: Request,
    draft_id: uuid.UUID,
    body: DraftPatchBody,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ExpenseDraftService, Depends(get_expense_draft_service)],
) -> ExpenseDraftResponse:
    view = service.update(
        principal,
        draft_id,
        body.to_update(),
        request_id=getattr(request.state, "request_id", None),
    )
    return ExpenseDraftResponse.from_view(view)
