import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.persistence.models import ExpenseCategory, MerchantCategoryMapping

FALLBACK_CATEGORY_CODE = "OTHER"


class ExpenseCategoryRepository:
    """Categories and merchant mappings. Every query takes organization_id."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, category: ExpenseCategory) -> None:
        self._session.add(category)

    def get(self, organization_id: uuid.UUID, category_id: uuid.UUID) -> ExpenseCategory | None:
        return self._session.scalar(
            select(ExpenseCategory).where(
                ExpenseCategory.organization_id == organization_id,
                ExpenseCategory.id == category_id,
            )
        )

    def get_by_code(self, organization_id: uuid.UUID, code: str) -> ExpenseCategory | None:
        return self._session.scalar(
            select(ExpenseCategory).where(
                ExpenseCategory.organization_id == organization_id,
                ExpenseCategory.code == code,
            )
        )

    def list_categories(
        self, organization_id: uuid.UUID, *, active_only: bool = False, limit: int | None = None
    ) -> Sequence[ExpenseCategory]:
        query = select(ExpenseCategory).where(ExpenseCategory.organization_id == organization_id)
        if active_only:
            query = query.where(ExpenseCategory.active.is_(True))
        # The catch-all goes last, so pickers and the classifier see the specific ones first.
        query = query.order_by(ExpenseCategory.code == FALLBACK_CATEGORY_CODE, ExpenseCategory.code)
        if limit is not None:
            query = query.limit(limit)
        return self._session.scalars(query).all()

    def has_active(self, organization_id: uuid.UUID) -> bool:
        return bool(self.list_categories(organization_id, active_only=True, limit=1))

    def add_mapping(self, mapping: MerchantCategoryMapping) -> None:
        self._session.add(mapping)

    def delete_mapping(self, mapping: MerchantCategoryMapping) -> None:
        self._session.delete(mapping)

    def get_mapping(
        self, organization_id: uuid.UUID, mapping_id: uuid.UUID
    ) -> MerchantCategoryMapping | None:
        return self._session.scalar(
            select(MerchantCategoryMapping).where(
                MerchantCategoryMapping.organization_id == organization_id,
                MerchantCategoryMapping.id == mapping_id,
            )
        )

    def find_mapping(
        self, organization_id: uuid.UUID, merchant_key: str
    ) -> MerchantCategoryMapping | None:
        return self._session.scalar(
            select(MerchantCategoryMapping).where(
                MerchantCategoryMapping.organization_id == organization_id,
                MerchantCategoryMapping.merchant_key == merchant_key,
            )
        )

    def list_mappings(self, organization_id: uuid.UUID) -> Sequence[MerchantCategoryMapping]:
        return self._session.scalars(
            select(MerchantCategoryMapping)
            .where(MerchantCategoryMapping.organization_id == organization_id)
            .order_by(MerchantCategoryMapping.merchant_key)
        ).all()
