import uuid
from datetime import datetime
from typing import Annotated, Any, Self

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.api.dependencies import get_expense_category_service, get_principal
from app.domain.expenses.categories import CATEGORY_CODE_PATTERN
from app.security.principal import Principal
from app.services.expense_categories import (
    CategoryView,
    ExpenseCategoryService,
    MerchantMappingView,
)

router = APIRouter(tags=["expense categories"])

_Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
_Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]
# Accounting mapping per export adapter (ADR-017), e.g. {"quickbooks": {"expense_account_id":
# "13"}}. Opaque to the application: each adapter reads its own section.
_MappingKey = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
_MappingValue = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]
_ExternalMapping = Annotated[
    dict[_MappingKey, Annotated[dict[_MappingKey, _MappingValue], Field(max_length=10)]],
    Field(max_length=5),
]


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


class CategoryCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: Annotated[str, StringConstraints(pattern=CATEGORY_CODE_PATTERN)]
    name: _Name
    description: _Description | None = None


class CategoryPatchBody(BaseModel):
    """Only the fields present are changed. `description: null` clears it; `name` and `active`
    can't be null. The code is immutable."""

    model_config = ConfigDict(extra="forbid")

    name: _Name | None = None
    description: _Description | None = None
    active: bool | None = None
    # Replaces the whole mapping; {} clears it.
    external_mapping: _ExternalMapping | None = None

    @model_validator(mode="after")
    def _required_not_null(self) -> Self:
        for field in ("name", "active", "external_mapping"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self

    def changes(self) -> dict[str, Any]:
        changes = self.model_dump(include=self.model_fields_set)
        if "description" in changes:
            changes["description"] = changes["description"] or None
        return changes


class CategoryResponse(BaseModel):
    category_id: uuid.UUID
    code: str
    name: str
    description: str | None
    active: bool
    external_mapping: dict[str, Any]
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_view(cls, view: CategoryView) -> "CategoryResponse":
        return cls(**view.__dict__)


class MappingCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    merchant: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    category_id: uuid.UUID


class MappingResponse(BaseModel):
    mapping_id: uuid.UUID
    merchant_key: str
    category_id: uuid.UUID
    created_at: datetime

    @classmethod
    def from_view(cls, view: MerchantMappingView) -> "MappingResponse":
        return cls(**view.__dict__)


@router.get("/expense-categories")
def list_expense_categories(
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ExpenseCategoryService, Depends(get_expense_category_service)],
) -> list[CategoryResponse]:
    return [CategoryResponse.from_view(view) for view in service.list_categories(principal)]


@router.post("/expense-categories", status_code=status.HTTP_201_CREATED)
def create_expense_category(
    request: Request,
    body: CategoryCreateBody,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ExpenseCategoryService, Depends(get_expense_category_service)],
) -> CategoryResponse:
    view = service.create_category(
        principal,
        code=body.code,
        name=body.name,
        description=body.description or None,
        request_id=_request_id(request),
    )
    return CategoryResponse.from_view(view)


@router.patch("/expense-categories/{category_id}")
def update_expense_category(
    request: Request,
    category_id: uuid.UUID,
    body: CategoryPatchBody,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ExpenseCategoryService, Depends(get_expense_category_service)],
) -> CategoryResponse:
    view = service.update_category(
        principal, category_id, changes=body.changes(), request_id=_request_id(request)
    )
    return CategoryResponse.from_view(view)


@router.get("/merchant-category-mappings")
def list_merchant_mappings(
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ExpenseCategoryService, Depends(get_expense_category_service)],
) -> list[MappingResponse]:
    return [MappingResponse.from_view(view) for view in service.list_mappings(principal)]


@router.post("/merchant-category-mappings", status_code=status.HTTP_201_CREATED)
def create_merchant_mapping(
    request: Request,
    body: MappingCreateBody,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ExpenseCategoryService, Depends(get_expense_category_service)],
) -> MappingResponse:
    view = service.create_mapping(
        principal,
        merchant=body.merchant,
        category_id=body.category_id,
        request_id=_request_id(request),
    )
    return MappingResponse.from_view(view)


@router.delete("/merchant-category-mappings/{mapping_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_merchant_mapping(
    request: Request,
    mapping_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ExpenseCategoryService, Depends(get_expense_category_service)],
) -> Response:
    service.delete_mapping(principal, mapping_id, request_id=_request_id(request))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
