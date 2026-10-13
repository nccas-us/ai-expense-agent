import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import ColumnElement, Select, and_, or_, select, tuple_
from sqlalchemy.orm import Session

from app.persistence.models import (
    DuplicateFinding,
    ExpenseAssessment,
    ExpenseDraft,
    PolicyRuleResult,
    Receipt,
    ReceiptExtraction,
)


@dataclass(frozen=True)
class DraftDuplicateRow:
    draft: ExpenseDraft
    receipt_sha256: str
    receipt_number: str | None


class ExpenseAssessmentRepository:
    """Assessments with their rule results and duplicate findings: insert-only evidence. Every
    query takes organization_id."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(
        self,
        assessment: ExpenseAssessment,
        results: Sequence[PolicyRuleResult],
        findings: Sequence[DuplicateFinding],
    ) -> None:
        self._session.add(assessment)
        self._session.flush()  # children reference the assessment
        self._session.add_all([*results, *findings])

    def get(self, organization_id: uuid.UUID, assessment_id: uuid.UUID) -> ExpenseAssessment | None:
        return self._session.scalar(
            select(ExpenseAssessment).where(
                ExpenseAssessment.organization_id == organization_id,
                ExpenseAssessment.id == assessment_id,
            )
        )

    def latest(self, organization_id: uuid.UUID, draft_id: uuid.UUID) -> ExpenseAssessment | None:
        return self._session.scalar(
            select(ExpenseAssessment)
            .where(
                ExpenseAssessment.organization_id == organization_id,
                ExpenseAssessment.draft_id == draft_id,
            )
            .order_by(ExpenseAssessment.created_at.desc(), ExpenseAssessment.id.desc())
            .limit(1)
        )

    def results(
        self, organization_id: uuid.UUID, assessment_id: uuid.UUID
    ) -> Sequence[PolicyRuleResult]:
        return self._session.scalars(
            select(PolicyRuleResult)
            .where(
                PolicyRuleResult.organization_id == organization_id,
                PolicyRuleResult.assessment_id == assessment_id,
            )
            .order_by(PolicyRuleResult.position)
        ).all()

    def findings(
        self, organization_id: uuid.UUID, assessment_id: uuid.UUID
    ) -> Sequence[DuplicateFinding]:
        return self._session.scalars(
            select(DuplicateFinding)
            .where(
                DuplicateFinding.organization_id == organization_id,
                DuplicateFinding.assessment_id == assessment_id,
            )
            .order_by(DuplicateFinding.position)
        ).all()

    def duplicate_evidence(
        self, organization_id: uuid.UUID, draft: ExpenseDraft
    ) -> DraftDuplicateRow | None:
        row = self._session.execute(
            self._evidence_query(organization_id).where(ExpenseDraft.id == draft.id)
        ).first()
        return DraftDuplicateRow(row[0], row[1], row[2]) if row else None

    def duplicate_candidates(
        self,
        organization_id: uuid.UUID,
        subject: DraftDuplicateRow,
        *,
        near_date_window_days: int,
        limit: int,
    ) -> list[DraftDuplicateRow]:
        """Earlier drafts that share the receipt file, the raw receipt number, or the amount
        (optionally near the date). The domain decides which of them actually match.

        Only drafts created before the subject are candidates, so the first of two copies stays
        clean and the later one is flagged."""
        draft = subject.draft
        shares: list[ColumnElement[bool]] = [Receipt.sha256 == subject.receipt_sha256]
        if subject.receipt_number:
            shares.append(ReceiptExtraction.receipt_number == subject.receipt_number)
        if draft.amount is not None and draft.currency is not None:
            same_amount = and_(
                ExpenseDraft.currency == draft.currency, ExpenseDraft.amount == draft.amount
            )
            if draft.transaction_date is not None:
                window = timedelta(days=near_date_window_days)
                same_amount = and_(
                    same_amount,
                    ExpenseDraft.transaction_date.between(
                        draft.transaction_date - window, draft.transaction_date + window
                    ),
                )
            shares.append(same_amount)
        rows = self._session.execute(
            self._evidence_query(organization_id)
            .where(
                ExpenseDraft.id != draft.id,
                tuple_(ExpenseDraft.created_at, ExpenseDraft.id) < (draft.created_at, draft.id),
                or_(*shares),
            )
            .order_by(ExpenseDraft.created_at.desc(), ExpenseDraft.id.desc())
            .limit(limit)
        ).all()
        return [DraftDuplicateRow(row[0], row[1], row[2]) for row in rows]

    def drafts(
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

    @staticmethod
    def _evidence_query(
        organization_id: uuid.UUID,
    ) -> Select[tuple[ExpenseDraft, str, str | None]]:
        return (
            select(ExpenseDraft, Receipt.sha256, ReceiptExtraction.receipt_number)
            .join(
                Receipt,
                and_(
                    Receipt.id == ExpenseDraft.receipt_id,
                    Receipt.organization_id == organization_id,
                ),
            )
            .join(
                ReceiptExtraction,
                and_(
                    ReceiptExtraction.id == ExpenseDraft.extraction_id,
                    ReceiptExtraction.organization_id == organization_id,
                ),
            )
            .where(ExpenseDraft.organization_id == organization_id)
        )
