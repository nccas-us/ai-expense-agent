"""Approver assignments: who approves each employee's claims (Phase 5, ADR-015).

Changing an employee's approver moves their open manager steps to the new approver in the
same transaction, so a claim never waits on someone who no longer holds the role. Removing an
assignment leaves open steps where they are; the employee can't submit new claims until one
is assigned again.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from app.domain.approvals.routing import ApprovalRequestStatus
from app.domain.audit.events import ActorType, AuditAction, EntityType
from app.domain.errors import AuthorizationError, InvalidInput, NotFound
from app.domain.policies.rules import ApprovalLevel
from app.persistence.db import utcnow
from app.persistence.models import ApproverAssignment, AuditEvent
from app.persistence.repositories.audit_events import AuditEventRepository
from app.persistence.repositories.expense_claims import ExpenseClaimRepository
from app.security.authorization import (
    can_manage_approver_assignments,
    can_view_approver_assignments,
)
from app.security.principal import Principal
from app.services.expense_claims import ClaimWorkflow


@dataclass(frozen=True)
class ApproverAssignmentView:
    employee_user_id: uuid.UUID
    approver_user_id: uuid.UUID
    updated_by_user_id: uuid.UUID
    created_at: datetime
    updated_at: datetime
    # Open manager steps moved to the new approver by this change (writes only).
    reassigned_request_count: int = 0


class ApproverAssignmentService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._claims = ExpenseClaimRepository(session)
        self._audit = AuditEventRepository(session)
        self._workflow = ClaimWorkflow(session)

    def list(self, principal: Principal) -> list[ApproverAssignmentView]:
        if not can_view_approver_assignments(principal):
            raise AuthorizationError("Approver assignments are visible to admin, finance, audit.")
        return [_view(row) for row in self._claims.list_assignments(principal.organization_id)]

    def set(
        self,
        principal: Principal,
        employee_user_id: uuid.UUID,
        approver_user_id: uuid.UUID,
        *,
        request_id: str | None,
        now: datetime | None = None,
    ) -> ApproverAssignmentView:
        self._require_manager(principal)
        if employee_user_id == approver_user_id:
            raise InvalidInput("An employee cannot approve their own expenses.")
        now = now or utcnow()
        org = principal.organization_id
        self._claims.lock_assignment_key(org, employee_user_id)
        assignment = self._claims.get_assignment(org, employee_user_id, for_update=True)
        previous = assignment.approver_user_id if assignment is not None else None
        if assignment is not None and previous == approver_user_id:
            return _view(assignment)
        if assignment is None:
            assignment = ApproverAssignment(
                id=uuid.uuid4(),
                organization_id=org,
                employee_user_id=employee_user_id,
                approver_user_id=approver_user_id,
                updated_by_user_id=principal.user_id,
            )
            self._claims.add_assignment(assignment)
        else:
            assignment.approver_user_id = approver_user_id
            assignment.updated_by_user_id = principal.user_id
        self._append(
            principal,
            AuditAction.APPROVER_ASSIGNMENT_SET,
            assignment,
            request_id,
            {
                "employee_user_id": str(employee_user_id),
                "approver_user_id": str(approver_user_id),
                "previous_approver_user_id": str(previous) if previous else None,
            },
        )
        reassigned = self._reroute(principal, employee_user_id, approver_user_id, request_id, now)
        self._session.commit()
        return _view(assignment, reassigned)

    def remove(
        self, principal: Principal, employee_user_id: uuid.UUID, *, request_id: str | None
    ) -> None:
        self._require_manager(principal)
        org = principal.organization_id
        self._claims.lock_assignment_key(org, employee_user_id)
        assignment = self._claims.get_assignment(org, employee_user_id, for_update=True)
        if assignment is None:
            raise NotFound("No approver is assigned to this employee.")
        self._append(
            principal,
            AuditAction.APPROVER_ASSIGNMENT_REMOVED,
            assignment,
            request_id,
            {
                "employee_user_id": str(employee_user_id),
                "approver_user_id": str(assignment.approver_user_id),
            },
        )
        self._claims.delete_assignment(assignment)
        self._session.commit()

    def _reroute(
        self,
        principal: Principal,
        employee_user_id: uuid.UUID,
        approver_user_id: uuid.UUID,
        request_id: str | None,
        now: datetime,
    ) -> int:
        moved = 0
        org = principal.organization_id
        for claim in self._claims.pending_for_employee(org, employee_user_id):
            request = self._claims.pending_request(org, claim.id, for_update=True)
            if (
                request is None
                or request.level != ApprovalLevel.MANAGER.value
                or request.approver_user_id == approver_user_id
            ):
                continue
            request.status = ApprovalRequestStatus.CANCELLED.value
            request.completed_by_user_id = principal.user_id
            request.completed_at = now
            self._session.flush()  # one PENDING step per claim
            replacement = self._workflow.open_step(
                claim,
                request.sequence,
                ApprovalLevel.MANAGER,
                approver_user_id,
                actor=principal,
                request_id=request_id,
                now=now,
            )
            self._workflow.audit(
                claim,
                AuditAction.APPROVAL_REASSIGNED,
                principal,
                request_id,
                {
                    "cancelled_approval_request_id": str(request.id),
                    "approval_request_id": str(replacement.id),
                    "previous_approver_user_id": str(request.approver_user_id),
                    "approver_user_id": str(approver_user_id),
                },
            )
            moved += 1
        return moved

    def _require_manager(self, principal: Principal) -> None:
        if not can_manage_approver_assignments(principal):
            raise AuthorizationError("Only administrators can assign approvers.")

    def _append(
        self,
        principal: Principal,
        action: AuditAction,
        assignment: ApproverAssignment,
        request_id: str | None,
        metadata: dict[str, str | None],
    ) -> None:
        self._audit.append(
            AuditEvent(
                id=uuid.uuid4(),
                organization_id=principal.organization_id,
                actor_type=ActorType.USER.value,
                actor_id=principal.user_id,
                action=action.value,
                entity_type=EntityType.APPROVER_ASSIGNMENT.value,
                entity_id=assignment.id,
                request_id=request_id,
                event_metadata=metadata,
            )
        )


def _view(row: ApproverAssignment, reassigned: int = 0) -> ApproverAssignmentView:
    return ApproverAssignmentView(
        employee_user_id=row.employee_user_id,
        approver_user_id=row.approver_user_id,
        updated_by_user_id=row.updated_by_user_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
        reassigned_request_count=reassigned,
    )
