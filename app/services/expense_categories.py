"""Expense category and merchant mapping administration (Phase 3, ADR-013).

Categories are deactivated, never deleted, because drafts and recommendations refer to them.
Codes are immutable: policy rules (Phase 4) and the AI classifier refer to them by code.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domain.audit.events import ActorType, AuditAction, EntityType
from app.domain.errors import (
    AuthorizationError,
    CategoryCodeExists,
    InvalidCategory,
    InvalidInput,
    MerchantMappingExists,
    NotFound,
)
from app.domain.expenses.categories import is_category_code, normalize_merchant
from app.persistence.models import AuditEvent, ExpenseCategory, MerchantCategoryMapping
from app.persistence.repositories.audit_events import AuditEventRepository
from app.persistence.repositories.expense_categories import ExpenseCategoryRepository
from app.security.authorization import can_manage_expense_categories, can_view_merchant_mappings
from app.security.principal import Principal


@dataclass(frozen=True)
class CategoryView:
    category_id: uuid.UUID
    code: str
    name: str
    description: str | None
    active: bool
    external_mapping: dict[str, Any]
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class MerchantMappingView:
    mapping_id: uuid.UUID
    merchant_key: str
    category_id: uuid.UUID
    created_at: datetime


class ExpenseCategoryService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._categories = ExpenseCategoryRepository(session)
        self._audit = AuditEventRepository(session)

    def list_categories(self, principal: Principal) -> list[CategoryView]:
        # Every member of the organization needs the list to categorize their own expenses.
        rows = self._categories.list_categories(principal.organization_id)
        return [_category_view(row) for row in rows]

    def create_category(
        self,
        principal: Principal,
        *,
        code: str,
        name: str,
        description: str | None,
        request_id: str | None,
    ) -> CategoryView:
        self._require_manager(principal)
        if not is_category_code(code):
            raise InvalidInput("Category code must match ^[A-Z][A-Z0-9_]{1,31}$.")
        existing = self._categories.get_by_code(principal.organization_id, code)
        if existing is not None:
            raise _code_exists(existing)
        category = ExpenseCategory(
            id=uuid.uuid4(),
            organization_id=principal.organization_id,
            code=code,
            name=name,
            description=description,
            active=True,
            external_mapping_json={},
        )
        self._categories.add(category)
        self._append(
            principal,
            AuditAction.EXPENSE_CATEGORY_CREATED,
            EntityType.EXPENSE_CATEGORY,
            category.id,
            request_id,
            {"code": code},
        )
        try:
            self._session.commit()
        except IntegrityError:
            # A concurrent create with the same code won the race.
            self._session.rollback()
            winner = self._categories.get_by_code(principal.organization_id, code)
            if winner is not None:
                raise _code_exists(winner) from None
            raise
        return _category_view(category)

    def update_category(
        self,
        principal: Principal,
        category_id: uuid.UUID,
        *,
        changes: dict[str, Any],
        request_id: str | None,
    ) -> CategoryView:
        """`changes` may hold `name`, `description`, `active` and `external_mapping` (already
        validated)."""
        self._require_manager(principal)
        category = self._categories.get(principal.organization_id, category_id)
        if category is None:
            raise NotFound("Expense category not found.")
        changed = sorted(
            key
            for key, value in changes.items()
            if getattr(category, _COLUMN.get(key, key)) != value
        )
        if not changed:
            return _category_view(category)
        for key in changed:
            setattr(category, _COLUMN.get(key, key), changes[key])
        self._append(
            principal,
            AuditAction.EXPENSE_CATEGORY_UPDATED,
            EntityType.EXPENSE_CATEGORY,
            category.id,
            request_id,
            {"code": category.code, "changed_fields": changed, "active": category.active},
        )
        self._session.commit()
        return _category_view(category)

    def list_mappings(self, principal: Principal) -> list[MerchantMappingView]:
        if not can_view_merchant_mappings(principal):
            raise AuthorizationError("Merchant mappings are visible to admin, finance and audit.")
        rows = self._categories.list_mappings(principal.organization_id)
        return [_mapping_view(row) for row in rows]

    def create_mapping(
        self,
        principal: Principal,
        *,
        merchant: str,
        category_id: uuid.UUID,
        request_id: str | None,
    ) -> MerchantMappingView:
        self._require_manager(principal)
        key = normalize_merchant(merchant)
        if not key:
            raise InvalidInput("Merchant name has no letters or digits.")
        category = self._categories.get(principal.organization_id, category_id)
        if category is None or not category.active:
            raise InvalidCategory("Category does not exist or is inactive.")
        existing = self._categories.find_mapping(principal.organization_id, key)
        if existing is not None:
            raise _mapping_exists(existing)
        mapping = MerchantCategoryMapping(
            id=uuid.uuid4(),
            organization_id=principal.organization_id,
            merchant_key=key,
            category_id=category.id,
            created_by_user_id=principal.user_id,
        )
        self._categories.add_mapping(mapping)
        self._append(
            principal,
            AuditAction.MERCHANT_MAPPING_CREATED,
            EntityType.MERCHANT_MAPPING,
            mapping.id,
            request_id,
            # The key is configuration, not receipt content, so it is safe to record.
            {"merchant_key": key, "category_id": str(category.id)},
        )
        try:
            self._session.commit()
        except IntegrityError:
            self._session.rollback()
            winner = self._categories.find_mapping(principal.organization_id, key)
            if winner is not None:
                raise _mapping_exists(winner) from None
            raise
        return _mapping_view(mapping)

    def delete_mapping(
        self, principal: Principal, mapping_id: uuid.UUID, *, request_id: str | None
    ) -> None:
        """Existing drafts keep their category; only future matches change."""
        self._require_manager(principal)
        mapping = self._categories.get_mapping(principal.organization_id, mapping_id)
        if mapping is None:
            raise NotFound("Merchant mapping not found.")
        self._append(
            principal,
            AuditAction.MERCHANT_MAPPING_DELETED,
            EntityType.MERCHANT_MAPPING,
            mapping.id,
            request_id,
            {"merchant_key": mapping.merchant_key, "category_id": str(mapping.category_id)},
        )
        self._categories.delete_mapping(mapping)
        self._session.commit()

    def _require_manager(self, principal: Principal) -> None:
        if not can_manage_expense_categories(principal):
            raise AuthorizationError("Only administrators can change expense categories.")

    def _append(
        self,
        principal: Principal,
        action: AuditAction,
        entity_type: EntityType,
        entity_id: uuid.UUID,
        request_id: str | None,
        metadata: dict[str, Any],
    ) -> None:
        self._audit.append(
            AuditEvent(
                id=uuid.uuid4(),
                organization_id=principal.organization_id,
                actor_type=ActorType.USER.value,
                actor_id=principal.user_id,
                action=action.value,
                entity_type=entity_type.value,
                entity_id=entity_id,
                request_id=request_id,
                event_metadata=metadata,
            )
        )


# API field -> model attribute, where they differ.
_COLUMN = {"external_mapping": "external_mapping_json"}


def _code_exists(existing: ExpenseCategory) -> CategoryCodeExists:
    return CategoryCodeExists(
        "A category with this code already exists.",
        details={"category_id": str(existing.id)},
    )


def _mapping_exists(existing: MerchantCategoryMapping) -> MerchantMappingExists:
    return MerchantMappingExists(
        "A mapping for this merchant already exists.",
        details={"mapping_id": str(existing.id)},
    )


def _category_view(row: ExpenseCategory) -> CategoryView:
    return CategoryView(
        category_id=row.id,
        code=row.code,
        name=row.name,
        description=row.description,
        active=row.active,
        external_mapping=dict(row.external_mapping_json),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _mapping_view(row: MerchantCategoryMapping) -> MerchantMappingView:
    return MerchantMappingView(
        mapping_id=row.id,
        merchant_key=row.merchant_key,
        category_id=row.category_id,
        created_at=row.created_at,
    )
