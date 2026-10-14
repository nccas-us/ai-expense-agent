import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.persistence.models import (
    CategoryRecommendation,
    ExpenseClaimItem,
    ExpenseDraft,
    ExpenseDraftRevision,
)


class ExpenseDraftRepository:
    """Drafts, their revisions and category recommendations. Revisions and recommendations are
    insert-only evidence. Every query takes organization_id."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, draft: ExpenseDraft) -> None:
        self._session.add(draft)

    def get(
        self, organization_id: uuid.UUID, draft_id: uuid.UUID, *, for_update: bool = False
    ) -> ExpenseDraft | None:
        query = select(ExpenseDraft).where(
            ExpenseDraft.organization_id == organization_id, ExpenseDraft.id == draft_id
        )
        if for_update:
            query = query.with_for_update()
        return self._session.scalar(query)

    def list(
        self,
        organization_id: uuid.UUID,
        *,
        employee_user_id: uuid.UUID | None,
        limit: int,
        offset: int,
    ) -> Sequence[ExpenseDraft]:
        query = select(ExpenseDraft).where(ExpenseDraft.organization_id == organization_id)
        if employee_user_id is not None:
            query = query.where(ExpenseDraft.employee_user_id == employee_user_id)
        query = query.order_by(ExpenseDraft.created_at.desc(), ExpenseDraft.id.desc())
        return self._session.scalars(query.limit(limit).offset(offset)).all()

    def many(
        self, organization_id: uuid.UUID, draft_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, ExpenseDraft]:
        if not draft_ids:
            return {}
        rows = self._session.scalars(
            select(ExpenseDraft).where(
                ExpenseDraft.organization_id == organization_id, ExpenseDraft.id.in_(draft_ids)
            )
        ).all()
        return {row.id: row for row in rows}

    def unassigned(
        self, organization_id: uuid.UUID, employee_user_id: uuid.UUID
    ) -> Sequence[ExpenseDraft]:
        """The employee's drafts that are in no report yet."""
        taken = select(ExpenseClaimItem.draft_id).where(
            ExpenseClaimItem.organization_id == organization_id
        )
        return self._session.scalars(
            select(ExpenseDraft)
            .where(
                ExpenseDraft.organization_id == organization_id,
                ExpenseDraft.employee_user_id == employee_user_id,
                ExpenseDraft.id.not_in(taken),
            )
            .order_by(ExpenseDraft.created_at.desc(), ExpenseDraft.id.desc())
        ).all()

    def get_for_receipt(
        self, organization_id: uuid.UUID, receipt_id: uuid.UUID
    ) -> ExpenseDraft | None:
        return self._session.scalar(
            select(ExpenseDraft).where(
                ExpenseDraft.organization_id == organization_id,
                ExpenseDraft.receipt_id == receipt_id,
            )
        )

    def add_revision(self, revision: ExpenseDraftRevision) -> None:
        self._session.add(revision)

    def list_revisions(
        self, organization_id: uuid.UUID, draft_id: uuid.UUID
    ) -> Sequence[ExpenseDraftRevision]:
        return self._session.scalars(
            select(ExpenseDraftRevision)
            .where(
                ExpenseDraftRevision.organization_id == organization_id,
                ExpenseDraftRevision.draft_id == draft_id,
            )
            .order_by(ExpenseDraftRevision.version)
        ).all()

    def add_recommendation(self, recommendation: CategoryRecommendation) -> None:
        self._session.add(recommendation)

    def get_latest_recommendation(
        self, organization_id: uuid.UUID, draft_id: uuid.UUID
    ) -> CategoryRecommendation | None:
        return self._session.scalar(
            select(CategoryRecommendation)
            .where(
                CategoryRecommendation.organization_id == organization_id,
                CategoryRecommendation.draft_id == draft_id,
            )
            .order_by(
                CategoryRecommendation.draft_version.desc(),
                CategoryRecommendation.created_at.desc(),
                CategoryRecommendation.id.desc(),
            )
            .limit(1)
        )
