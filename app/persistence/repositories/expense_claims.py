import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from app.domain.approvals.notifications import NotificationStatus
from app.domain.approvals.routing import ApprovalRequestStatus
from app.domain.expenses.claims import ClaimStatus
from app.persistence.models import (
    ApprovalAction,
    ApprovalRequest,
    ApproverAssignment,
    AuditEvent,
    ExpenseClaim,
    ExpenseClaimItem,
    NotificationOutbox,
)


class ExpenseClaimRepository:
    """Claims, approval steps and actions, approver assignments and the notification outbox.
    Approval actions are insert-only. Every query takes organization_id, except the outbox
    claim, which the worker runs across organizations."""

    def __init__(self, session: Session) -> None:
        self._session = session

    @property
    def session(self) -> Session:
        return self._session

    # --- claims ---------------------------------------------------------------------------

    def add(self, claim: ExpenseClaim) -> None:
        self._session.add(claim)

    def get(
        self, organization_id: uuid.UUID, claim_id: uuid.UUID, *, for_update: bool = False
    ) -> ExpenseClaim | None:
        query = select(ExpenseClaim).where(
            ExpenseClaim.organization_id == organization_id, ExpenseClaim.id == claim_id
        )
        if for_update:
            # populate_existing: a row read earlier in this session is refreshed under the lock.
            query = query.with_for_update().execution_options(populate_existing=True)
        return self._session.scalar(query)

    def delete(self, claim: ExpenseClaim) -> None:
        self._session.delete(claim)

    def claim_for_draft(
        self, organization_id: uuid.UUID, draft_id: uuid.UUID
    ) -> ExpenseClaim | None:
        """The report a draft belongs to, if any."""
        return self._session.scalar(
            select(ExpenseClaim)
            .join(ExpenseClaimItem, ExpenseClaimItem.claim_id == ExpenseClaim.id)
            .where(
                ExpenseClaim.organization_id == organization_id,
                ExpenseClaimItem.organization_id == organization_id,
                ExpenseClaimItem.draft_id == draft_id,
            )
        )

    # --- items ----------------------------------------------------------------------------

    def items(self, organization_id: uuid.UUID, claim_id: uuid.UUID) -> Sequence[ExpenseClaimItem]:
        return self._session.scalars(
            select(ExpenseClaimItem)
            .where(
                ExpenseClaimItem.organization_id == organization_id,
                ExpenseClaimItem.claim_id == claim_id,
            )
            .order_by(ExpenseClaimItem.position, ExpenseClaimItem.id)
        ).all()

    def item_for_draft(
        self, organization_id: uuid.UUID, draft_id: uuid.UUID
    ) -> ExpenseClaimItem | None:
        return self._session.scalar(
            select(ExpenseClaimItem).where(
                ExpenseClaimItem.organization_id == organization_id,
                ExpenseClaimItem.draft_id == draft_id,
            )
        )

    def item_counts(
        self, organization_id: uuid.UUID, claim_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, int]:
        if not claim_ids:
            return {}
        rows = self._session.execute(
            select(ExpenseClaimItem.claim_id, func.count())
            .where(
                ExpenseClaimItem.organization_id == organization_id,
                ExpenseClaimItem.claim_id.in_(claim_ids),
            )
            .group_by(ExpenseClaimItem.claim_id)
        ).all()
        return {claim_id: count for claim_id, count in rows}

    def add_item(self, item: ExpenseClaimItem) -> None:
        self._session.add(item)

    def delete_item(self, item: ExpenseClaimItem) -> None:
        self._session.delete(item)

    def list(
        self,
        organization_id: uuid.UUID,
        *,
        employee_user_id: uuid.UUID | None,
        status: ClaimStatus | None,
        limit: int,
        offset: int,
    ) -> Sequence[ExpenseClaim]:
        query = select(ExpenseClaim).where(ExpenseClaim.organization_id == organization_id)
        if employee_user_id is not None:
            query = query.where(ExpenseClaim.employee_user_id == employee_user_id)
        if status is not None:
            query = query.where(ExpenseClaim.status == status.value)
        query = query.order_by(ExpenseClaim.created_at.desc(), ExpenseClaim.id.desc())
        return self._session.scalars(query.limit(limit).offset(offset)).all()

    def pending_for_employee(
        self, organization_id: uuid.UUID, employee_user_id: uuid.UUID
    ) -> Sequence[ExpenseClaim]:
        return self._session.scalars(
            select(ExpenseClaim)
            .where(
                ExpenseClaim.organization_id == organization_id,
                ExpenseClaim.employee_user_id == employee_user_id,
                ExpenseClaim.status == ClaimStatus.PENDING_APPROVAL.value,
            )
            .order_by(ExpenseClaim.id)  # stable lock order
            .with_for_update()
        ).all()

    # --- approval requests ----------------------------------------------------------------

    def add_request(self, request: ApprovalRequest) -> None:
        self._session.add(request)

    def get_request(
        self, organization_id: uuid.UUID, request_id: uuid.UUID, *, for_update: bool = False
    ) -> ApprovalRequest | None:
        query = select(ApprovalRequest).where(
            ApprovalRequest.organization_id == organization_id, ApprovalRequest.id == request_id
        )
        if for_update:
            # populate_existing: a row read earlier in this session is refreshed under the lock.
            query = query.with_for_update().execution_options(populate_existing=True)
        return self._session.scalar(query)

    def pending_request(
        self, organization_id: uuid.UUID, claim_id: uuid.UUID, *, for_update: bool = False
    ) -> ApprovalRequest | None:
        query = select(ApprovalRequest).where(
            ApprovalRequest.organization_id == organization_id,
            ApprovalRequest.claim_id == claim_id,
            ApprovalRequest.status == ApprovalRequestStatus.PENDING.value,
        )
        if for_update:
            # populate_existing: a row read earlier in this session is refreshed under the lock.
            query = query.with_for_update().execution_options(populate_existing=True)
        return self._session.scalar(query)

    def requests(
        self, organization_id: uuid.UUID, claim_id: uuid.UUID
    ) -> Sequence[ApprovalRequest]:
        return self._session.scalars(
            select(ApprovalRequest)
            .where(
                ApprovalRequest.organization_id == organization_id,
                ApprovalRequest.claim_id == claim_id,
            )
            .order_by(
                ApprovalRequest.submission_number,
                ApprovalRequest.sequence,
                ApprovalRequest.created_at,
            )
        ).all()

    def was_assigned(
        self, organization_id: uuid.UUID, claim_id: uuid.UUID, user_id: uuid.UUID
    ) -> bool:
        return (
            self._session.scalar(
                select(ApprovalRequest.id)
                .where(
                    ApprovalRequest.organization_id == organization_id,
                    ApprovalRequest.claim_id == claim_id,
                    ApprovalRequest.approver_user_id == user_id,
                )
                .limit(1)
            )
            is not None
        )

    def approver_assigned_to_receipt(
        self, organization_id: uuid.UUID, receipt_id: uuid.UUID, user_id: uuid.UUID
    ) -> bool:
        """Whether a step of the claim made from this receipt was ever assigned to the user."""
        return (
            self._session.scalar(
                select(ApprovalRequest.id)
                .join(ExpenseClaimItem, ExpenseClaimItem.claim_id == ApprovalRequest.claim_id)
                .where(
                    ExpenseClaimItem.organization_id == organization_id,
                    ExpenseClaimItem.receipt_id == receipt_id,
                    ApprovalRequest.organization_id == organization_id,
                    ApprovalRequest.approver_user_id == user_id,
                )
                .limit(1)
            )
            is not None
        )

    def inbox(
        self,
        organization_id: uuid.UUID,
        *,
        user_id: uuid.UUID,
        include_user: bool,
        roles: Sequence[str],
        limit: int,
    ) -> Sequence[tuple[ApprovalRequest, ExpenseClaim]]:
        assigned = []
        if include_user:
            assigned.append(ApprovalRequest.approver_user_id == user_id)
        if roles:
            assigned.append(ApprovalRequest.approver_role.in_(roles))
        if not assigned:
            return []
        rows = self._session.execute(
            select(ApprovalRequest, ExpenseClaim)
            .join(ExpenseClaim, ExpenseClaim.id == ApprovalRequest.claim_id)
            .where(
                ApprovalRequest.organization_id == organization_id,
                ExpenseClaim.organization_id == organization_id,
                ApprovalRequest.status == ApprovalRequestStatus.PENDING.value,
                # Never one's own claim, even from a role pool.
                ExpenseClaim.employee_user_id != user_id,
                or_(*assigned),
            )
            .order_by(ApprovalRequest.created_at, ApprovalRequest.id)
            .limit(limit)
        ).all()
        return [(row[0], row[1]) for row in rows]

    # --- actions --------------------------------------------------------------------------

    def add_action(self, action: ApprovalAction) -> None:
        self._session.add(action)

    def actions(self, organization_id: uuid.UUID, claim_id: uuid.UUID) -> Sequence[ApprovalAction]:
        return self._session.scalars(
            select(ApprovalAction)
            .where(
                ApprovalAction.organization_id == organization_id,
                ApprovalAction.claim_id == claim_id,
            )
            .order_by(ApprovalAction.created_at, ApprovalAction.id)
        ).all()

    # --- approver assignments -------------------------------------------------------------

    def lock_assignment_key(self, organization_id: uuid.UUID, employee_user_id: uuid.UUID) -> None:
        """Serialize writes to one employee's assignment (the row may not exist yet)."""
        self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"approver_assignment:{organization_id}:{employee_user_id}"},
        )

    def get_assignment(
        self, organization_id: uuid.UUID, employee_user_id: uuid.UUID, *, for_update: bool = False
    ) -> ApproverAssignment | None:
        query = select(ApproverAssignment).where(
            ApproverAssignment.organization_id == organization_id,
            ApproverAssignment.employee_user_id == employee_user_id,
        )
        if for_update:
            # populate_existing: a row read earlier in this session is refreshed under the lock.
            query = query.with_for_update().execution_options(populate_existing=True)
        return self._session.scalar(query)

    def add_assignment(self, assignment: ApproverAssignment) -> None:
        self._session.add(assignment)

    def delete_assignment(self, assignment: ApproverAssignment) -> None:
        self._session.delete(assignment)

    def list_assignments(self, organization_id: uuid.UUID) -> Sequence[ApproverAssignment]:
        return self._session.scalars(
            select(ApproverAssignment)
            .where(ApproverAssignment.organization_id == organization_id)
            .order_by(ApproverAssignment.employee_user_id)
        ).all()

    # --- notifications --------------------------------------------------------------------

    def add_notification(self, notification: NotificationOutbox) -> None:
        self._session.add(notification)

    def claim_due_notification(self, now: datetime) -> NotificationOutbox | None:
        return self._session.scalar(
            select(NotificationOutbox)
            .where(
                NotificationOutbox.status == NotificationStatus.PENDING.value,
                NotificationOutbox.available_at <= now,
            )
            .order_by(NotificationOutbox.available_at, NotificationOutbox.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )

    # --- audit ----------------------------------------------------------------------------

    def audit_events(
        self, organization_id: uuid.UUID, entity_ids: Sequence[uuid.UUID]
    ) -> Sequence[AuditEvent]:
        return self._session.scalars(
            select(AuditEvent)
            .where(
                AuditEvent.organization_id == organization_id,
                AuditEvent.entity_id.in_(entity_ids),
            )
            .order_by(AuditEvent.created_at, AuditEvent.id)
        ).all()
