"""Expense claims and human approval (Phase 5, ADR-015).

Submission turns a READY draft into a claim: it runs a fresh assessment, copies the draft's
values and opens the first approval step, all in one transaction. Approvers act on one step at
a time; the claim is APPROVED when the last step approves, REJECTED by any rejection, and back
to NEEDS_INFO (draft editable) when an approver asks a question. Every action is an immutable
`approval_actions` row plus audit events, and notifications go through the outbox.

Lock order: draft, then approver assignment, then claim, then approval request. Keep it, or
submission, approval and reassignment can deadlock. Submission locks the assignment so a
concurrent reassignment either sees the new claim (and moves its step) or waits for it.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.domain.approvals.notifications import NotificationEvent, NotificationStatus
from app.domain.approvals.routing import (
    ACTION_RESULT,
    DEFAULT_APPROVAL_ROUTING,
    ApprovalActionType,
    ApprovalRequestStatus,
    ApprovalRoutingConfig,
    RejectionReason,
    next_step,
    plan_approvals,
)
from app.domain.audit.events import ActorType, AuditAction, EntityType
from app.domain.errors import (
    ApproverNotConfigured,
    AuthorizationError,
    DraftNotReady,
    InvalidStateTransition,
    NotFound,
)
from app.domain.expenses.claims import ClaimStatus, can_transition
from app.domain.expenses.decisions import Decision, DecisionReason
from app.domain.expenses.drafts import DraftStatus
from app.domain.policies.rules import ApprovalLevel
from app.persistence.db import utcnow
from app.persistence.models import (
    ApprovalAction,
    ApprovalRequest,
    AuditEvent,
    ExpenseClaim,
    ExpenseDraft,
    NotificationOutbox,
)
from app.persistence.repositories.audit_events import AuditEventRepository
from app.persistence.repositories.expense_assessments import ExpenseAssessmentRepository
from app.persistence.repositories.expense_claims import ExpenseClaimRepository
from app.persistence.repositories.expense_drafts import ExpenseDraftRepository
from app.persistence.repositories.export_jobs import ExportJobRepository
from app.security.authorization import (
    can_act_on_approval,
    can_submit_expense_draft,
    can_view_claim,
    can_view_claim_audit,
    can_view_claims_org_wide,
    can_view_expense_draft,
)
from app.security.principal import Principal, Role
from app.services.expense_assessments import AssessmentView, ExpenseAssessmentService

MAX_PAGE_SIZE = 100


@dataclass(frozen=True)
class ApprovalActionView:
    action: ApprovalActionType
    actor_user_id: uuid.UUID
    reason_code: RejectionReason | None
    comment: str | None
    created_at: datetime


@dataclass(frozen=True)
class ApprovalRequestView:
    approval_request_id: uuid.UUID
    submission_number: int
    sequence: int
    level: ApprovalLevel
    approver_user_id: uuid.UUID | None
    approver_role: str | None
    status: ApprovalRequestStatus
    assessment_id: uuid.UUID
    completed_by_user_id: uuid.UUID | None
    completed_at: datetime | None
    created_at: datetime
    actions: list[ApprovalActionView]


@dataclass(frozen=True)
class ClaimAssessmentView:
    assessment_id: uuid.UUID
    decision: Decision
    reason_codes: list[DecisionReason]
    required_approvals: list[ApprovalLevel]
    policy_set_id: uuid.UUID | None


@dataclass(frozen=True)
class ClaimExportView:
    export_job_id: uuid.UUID
    adapter_type: str
    status: str
    external_reference: str | None
    last_error_code: str | None


@dataclass(frozen=True)
class ClaimView:
    claim_id: uuid.UUID
    draft_id: uuid.UUID
    receipt_id: uuid.UUID
    employee_user_id: uuid.UUID
    status: ClaimStatus
    submission_number: int
    draft_version: int
    merchant: str
    transaction_date: date
    amount: dict[str, str]
    category_id: uuid.UUID
    business_purpose: str
    project_code: str | None
    client_name: str | None
    approval_plan: list[ApprovalLevel]
    routing_config_version: str
    assessment: ClaimAssessmentView | None
    # Only on single-claim reads.
    approvals: list[ApprovalRequestView] | None
    export: ClaimExportView | None
    submitted_at: datetime
    decided_at: datetime | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class InboxItemView:
    approval_request_id: uuid.UUID
    claim_id: uuid.UUID
    level: ApprovalLevel
    submission_number: int
    sequence: int
    requested_at: datetime
    employee_user_id: uuid.UUID
    merchant: str
    transaction_date: date
    amount: dict[str, str]
    category_id: uuid.UUID
    decision: Decision


@dataclass(frozen=True)
class AuditEventView:
    event_id: uuid.UUID
    action: str
    actor_type: str
    actor_id: uuid.UUID | None
    entity_type: str
    entity_id: uuid.UUID
    request_id: str | None
    metadata: dict[str, Any]
    created_at: datetime


def _money(claim: ExpenseClaim) -> dict[str, str]:
    return {"amount": str(claim.amount), "currency": claim.currency}


def _required(value: Any, name: str) -> Any:
    # A READY draft has every required field; anything else is a bug, not user input.
    if value is None:
        raise RuntimeError(f"READY draft is missing {name}.")
    return value


class ClaimWorkflow:
    """Steps, actions, audit and notifications shared by submission, approval and
    reassignment. Works inside the caller's transaction; never commits."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._claims = ExpenseClaimRepository(session)
        self._audit = AuditEventRepository(session)

    def open_step(
        self,
        claim: ExpenseClaim,
        sequence: int,
        level: ApprovalLevel,
        approver_user_id: uuid.UUID | None,
        *,
        actor: Principal,
        request_id: str | None,
        now: datetime,
    ) -> ApprovalRequest:
        role = Role.FINANCE.value if level is ApprovalLevel.FINANCE else None
        if role is None and approver_user_id is None:
            raise RuntimeError("A manager step needs an assigned approver.")
        request = ApprovalRequest(
            id=uuid.uuid4(),
            organization_id=claim.organization_id,
            claim_id=claim.id,
            submission_number=claim.submission_number,
            sequence=sequence,
            level=level.value,
            approver_user_id=None if role else approver_user_id,
            approver_role=role,
            assessment_id=claim.assessment_id,
            status=ApprovalRequestStatus.PENDING.value,
        )
        self._claims.add_request(request)
        self._session.flush()
        self.audit(
            claim,
            AuditAction.APPROVAL_REQUESTED,
            actor,
            request_id,
            {
                "approval_request_id": str(request.id),
                "submission_number": claim.submission_number,
                "sequence": sequence,
                "level": level.value,
                "approver_user_id": str(request.approver_user_id)
                if request.approver_user_id
                else None,
                "approver_role": role,
            },
        )
        self.notify(
            claim,
            NotificationEvent.APPROVAL_REQUESTED,
            now,
            user_id=request.approver_user_id,
            role=role,
            approval_request_id=request.id,
        )
        return request

    def notify(
        self,
        claim: ExpenseClaim,
        event: NotificationEvent,
        now: datetime,
        *,
        user_id: uuid.UUID | None = None,
        role: str | None = None,
        approval_request_id: uuid.UUID | None = None,
    ) -> None:
        self._claims.add_notification(
            NotificationOutbox(
                id=uuid.uuid4(),
                organization_id=claim.organization_id,
                event_type=event.value,
                recipient_user_id=user_id,
                recipient_role=role,
                claim_id=claim.id,
                approval_request_id=approval_request_id,
                status=NotificationStatus.PENDING.value,
                attempt_count=0,
                available_at=now,
            )
        )

    def audit(
        self,
        claim: ExpenseClaim,
        action: AuditAction,
        actor: Principal,
        request_id: str | None,
        metadata: dict[str, Any],
    ) -> None:
        # IDs, codes and versions only: no amounts, merchant names or comments.
        self._audit.append(
            AuditEvent(
                id=uuid.uuid4(),
                organization_id=claim.organization_id,
                actor_type=ActorType.USER.value,
                actor_id=actor.user_id,
                action=action.value,
                entity_type=EntityType.EXPENSE_CLAIM.value,
                entity_id=claim.id,
                request_id=request_id,
                event_metadata=metadata,
            )
        )


def transition(claim: ExpenseClaim, target: ClaimStatus) -> None:
    current = ClaimStatus(claim.status)
    if not can_transition(current, target):
        raise InvalidStateTransition(
            f"Claim cannot move from {current.value} to {target.value}.",
            details={"status": current.value},
        )
    claim.status = target.value


class ExpenseClaimService:
    def __init__(
        self, session: Session, routing: ApprovalRoutingConfig = DEFAULT_APPROVAL_ROUTING
    ) -> None:
        self._session = session
        self._routing = routing
        self._drafts = ExpenseDraftRepository(session)
        self._claims = ExpenseClaimRepository(session)
        self._assessment_rows = ExpenseAssessmentRepository(session)
        self._assessments = ExpenseAssessmentService(session)
        self._workflow = ClaimWorkflow(session)

    def submit(
        self,
        principal: Principal,
        draft_id: uuid.UUID,
        *,
        request_id: str | None,
        now: datetime | None = None,
    ) -> tuple[ClaimView, bool]:
        """Returns (claim, changed). Idempotent: submitting a claim that is already pending or
        decided returns it unchanged."""
        now = now or utcnow()
        org = principal.organization_id
        draft = self._drafts.get(org, draft_id, for_update=True)
        if draft is None or not can_view_expense_draft(principal, draft.employee_user_id):
            raise NotFound("Expense draft not found.")
        if not can_submit_expense_draft(principal, draft.employee_user_id):
            raise AuthorizationError("Only the employee who owns the draft can submit it.")
        assignment = self._claims.get_assignment(org, draft.employee_user_id, for_update=True)
        claim = self._claims.get_for_draft(org, draft.id, for_update=True)
        if claim is not None and ClaimStatus(claim.status) is not ClaimStatus.NEEDS_INFO:
            return self._view(claim), False
        if draft.status != DraftStatus.READY.value:
            raise DraftNotReady(
                "Complete the draft before submitting it.",
                details={"issue_codes": sorted({issue["code"] for issue in draft.issues_json})},
            )
        if assignment is None:
            raise ApproverNotConfigured(
                "No approver is assigned to you yet; ask an administrator to assign one."
            )

        recorded = self._assessments.record(principal, draft, request_id=request_id, now=now)
        assessment = recorded.assessment
        plan = plan_approvals(
            Decision(assessment.decision),
            [ApprovalLevel(level) for level in assessment.required_approvals_json],
            self._routing,
        )
        resubmission = claim is not None
        if claim is None:
            claim = ExpenseClaim(
                id=uuid.uuid4(),
                organization_id=org,
                employee_user_id=draft.employee_user_id,
                draft_id=draft.id,
                receipt_id=draft.receipt_id,
                status=ClaimStatus.PENDING_APPROVAL.value,
                submission_number=1,
            )
            self._claims.add(claim)
        else:
            transition(claim, ClaimStatus.PENDING_APPROVAL)
            claim.submission_number += 1
        self._copy_draft(claim, draft)
        claim.assessment_id = assessment.id
        claim.decision = assessment.decision
        claim.approval_plan_json = [level.value for level in plan]
        claim.routing_config_version = self._routing.version
        claim.submitted_at = now
        claim.decided_at = None
        self._session.flush()
        self._workflow.audit(
            claim,
            AuditAction.EXPENSE_CLAIM_SUBMITTED,
            principal,
            request_id,
            {
                "draft_id": str(draft.id),
                "draft_version": draft.version,
                "submission_number": claim.submission_number,
                "resubmission": resubmission,
                "assessment_id": str(assessment.id),
                "decision": assessment.decision,
                "approval_plan": claim.approval_plan_json,
                "routing_config_version": self._routing.version,
            },
        )
        self._workflow.open_step(
            claim,
            1,
            plan[0],
            assignment.approver_user_id,
            actor=principal,
            request_id=request_id,
            now=now,
        )
        self._session.commit()
        return self._view(claim), True

    def get(self, principal: Principal, claim_id: uuid.UUID) -> ClaimView:
        return self._view(self._visible_claim(principal, claim_id))

    def list_claims(
        self,
        principal: Principal,
        *,
        status: ClaimStatus | None,
        employee_user_id: uuid.UUID | None,
        limit: int,
        offset: int,
    ) -> list[ClaimView]:
        """Org-wide readers see every claim (optionally one employee's); everyone else sees
        their own. Approvers find theirs through the inbox."""
        if not can_view_claims_org_wide(principal):
            if employee_user_id not in (None, principal.user_id):
                raise AuthorizationError("You can only list your own claims.")
            employee_user_id = principal.user_id
        rows = self._claims.list(
            principal.organization_id,
            employee_user_id=employee_user_id,
            status=status,
            limit=min(limit, MAX_PAGE_SIZE),
            offset=offset,
        )
        return [self._view(row, detail=False) for row in rows]

    def assessment(self, principal: Principal, claim_id: uuid.UUID) -> AssessmentView:
        """The evidence behind the latest submission, for everyone who can see the claim
        (approvers can't read drafts, so this is how they see policy and duplicate results)."""
        claim = self._visible_claim(principal, claim_id)
        return self._assessments.view(principal, claim.draft_id, claim.assessment_id)

    def audit_events(self, principal: Principal, claim_id: uuid.UUID) -> list[AuditEventView]:
        claim = self._visible_claim(principal, claim_id)
        if not can_view_claim_audit(principal):
            raise AuthorizationError("Audit history is visible to finance, admin and audit.")
        # The claim's own events plus its draft's and receipt's: the full story (NFR-005).
        events = self._claims.audit_events(
            claim.organization_id, [claim.id, claim.draft_id, claim.receipt_id]
        )
        return [
            AuditEventView(
                event_id=event.id,
                action=event.action,
                actor_type=event.actor_type,
                actor_id=event.actor_id,
                entity_type=event.entity_type,
                entity_id=event.entity_id,
                request_id=event.request_id,
                metadata=dict(event.event_metadata),
                created_at=event.created_at,
            )
            for event in events
        ]

    def _copy_draft(self, claim: ExpenseClaim, draft: ExpenseDraft) -> None:
        claim.draft_version = draft.version
        claim.merchant = _required(draft.merchant, "merchant")
        claim.transaction_date = _required(draft.transaction_date, "transaction_date")
        claim.amount = _required(draft.amount, "amount")
        claim.currency = _required(draft.currency, "currency")
        claim.category_id = _required(draft.category_id, "category")
        claim.business_purpose = _required(draft.business_purpose, "business_purpose")
        claim.project_code = draft.project_code
        claim.client_name = draft.client_name

    def _visible_claim(self, principal: Principal, claim_id: uuid.UUID) -> ExpenseClaim:
        return visible_claim(self._claims, principal, claim_id)

    def _view(self, claim: ExpenseClaim, *, detail: bool = True) -> ClaimView:
        return claim_view(self._claims, self._assessment_rows, claim, detail=detail)


def visible_claim(
    claims: ExpenseClaimRepository, principal: Principal, claim_id: uuid.UUID
) -> ExpenseClaim:
    claim = claims.get(principal.organization_id, claim_id)
    if claim is None or not can_view_claim(
        principal,
        claim.employee_user_id,
        claims.was_assigned(claim.organization_id, claim.id, principal.user_id),
    ):
        raise NotFound("Expense claim not found.")
    return claim


def claim_view(
    claims: ExpenseClaimRepository,
    assessments: ExpenseAssessmentRepository,
    claim: ExpenseClaim,
    *,
    detail: bool = True,
) -> ClaimView:
    org = claim.organization_id
    approvals: list[ApprovalRequestView] | None = None
    assessment_view: ClaimAssessmentView | None = None
    export_view: ClaimExportView | None = None
    if detail:
        job = ExportJobRepository(claims.session).latest_for_claim(org, claim.id)
        if job is not None:
            export_view = ClaimExportView(
                export_job_id=job.id,
                adapter_type=job.adapter_type,
                status=job.status,
                external_reference=job.external_reference,
                last_error_code=job.last_error_code,
            )
        actions_by_request: dict[uuid.UUID, list[ApprovalActionView]] = {}
        for action in claims.actions(org, claim.id):
            actions_by_request.setdefault(action.approval_request_id, []).append(
                ApprovalActionView(
                    action=ApprovalActionType(action.action),
                    actor_user_id=action.actor_user_id,
                    reason_code=RejectionReason(action.reason_code) if action.reason_code else None,
                    comment=action.comment,
                    created_at=action.created_at,
                )
            )
        approvals = [
            ApprovalRequestView(
                approval_request_id=row.id,
                submission_number=row.submission_number,
                sequence=row.sequence,
                level=ApprovalLevel(row.level),
                approver_user_id=row.approver_user_id,
                approver_role=row.approver_role,
                status=ApprovalRequestStatus(row.status),
                assessment_id=row.assessment_id,
                completed_by_user_id=row.completed_by_user_id,
                completed_at=row.completed_at,
                created_at=row.created_at,
                actions=actions_by_request.get(row.id, []),
            )
            for row in claims.requests(org, claim.id)
        ]
        assessment = assessments.get(org, claim.assessment_id)
        if assessment is not None:
            assessment_view = ClaimAssessmentView(
                assessment_id=assessment.id,
                decision=Decision(assessment.decision),
                reason_codes=[DecisionReason(code) for code in assessment.reason_codes_json],
                required_approvals=[
                    ApprovalLevel(level) for level in assessment.required_approvals_json
                ],
                policy_set_id=assessment.policy_set_id,
            )
    return ClaimView(
        claim_id=claim.id,
        draft_id=claim.draft_id,
        receipt_id=claim.receipt_id,
        employee_user_id=claim.employee_user_id,
        status=ClaimStatus(claim.status),
        submission_number=claim.submission_number,
        draft_version=claim.draft_version,
        merchant=claim.merchant,
        transaction_date=claim.transaction_date,
        amount=_money(claim),
        category_id=claim.category_id,
        business_purpose=claim.business_purpose,
        project_code=claim.project_code,
        client_name=claim.client_name,
        approval_plan=[ApprovalLevel(level) for level in claim.approval_plan_json],
        routing_config_version=claim.routing_config_version,
        assessment=assessment_view,
        approvals=approvals,
        export=export_view,
        submitted_at=claim.submitted_at,
        decided_at=claim.decided_at,
        created_at=claim.created_at,
        updated_at=claim.updated_at,
    )


class ApprovalService:
    def __init__(self, session: Session, export_adapter: str | None = None) -> None:
        # The configured export target; final approval queues the export (ADR-016).
        self._export_adapter = export_adapter
        self._session = session
        self._claims = ExpenseClaimRepository(session)
        self._assessments = ExpenseAssessmentRepository(session)
        self._workflow = ClaimWorkflow(session)

    def inbox(self, principal: Principal, *, limit: int = 50) -> list[InboxItemView]:
        rows = self._claims.inbox(
            principal.organization_id,
            user_id=principal.user_id,
            include_user=principal.has_role(Role.APPROVER),
            roles=[Role.FINANCE.value] if principal.has_role(Role.FINANCE) else [],
            limit=min(limit, MAX_PAGE_SIZE),
        )
        return [
            InboxItemView(
                approval_request_id=request.id,
                claim_id=claim.id,
                level=ApprovalLevel(request.level),
                submission_number=request.submission_number,
                sequence=request.sequence,
                requested_at=request.created_at,
                employee_user_id=claim.employee_user_id,
                merchant=claim.merchant,
                transaction_date=claim.transaction_date,
                amount=_money(claim),
                category_id=claim.category_id,
                decision=Decision(claim.decision),
            )
            for request, claim in rows
        ]

    def act(
        self,
        principal: Principal,
        approval_request_id: uuid.UUID,
        action: ApprovalActionType,
        *,
        comment: str | None,
        reason_code: RejectionReason | None,
        request_id: str | None,
        now: datetime | None = None,
    ) -> ClaimView:
        now = now or utcnow()
        org = principal.organization_id
        found = self._claims.get_request(org, approval_request_id)
        if found is None:
            raise NotFound("Approval request not found.")
        claim = self._claims.get(org, found.claim_id, for_update=True)
        request = self._claims.get_request(org, approval_request_id, for_update=True)
        if claim is None or request is None:
            raise NotFound("Approval request not found.")
        if not can_act_on_approval(
            principal,
            employee_user_id=claim.employee_user_id,
            approver_user_id=request.approver_user_id,
            approver_role=request.approver_role,
        ):
            if can_view_claim(
                principal,
                claim.employee_user_id,
                self._claims.was_assigned(org, claim.id, principal.user_id),
            ):
                raise AuthorizationError("You are not the approver for this step.")
            raise NotFound("Approval request not found.")

        actions = self._claims.actions(org, claim.id)
        if request.status != ApprovalRequestStatus.PENDING.value:
            mine = [a for a in actions if a.approval_request_id == request.id]
            if mine and mine[-1].actor_user_id == principal.user_id and mine[-1].action == action:
                return self._view(claim)  # a retry of the action that closed this step
            raise InvalidStateTransition(
                "This approval step is no longer pending.", details={"status": request.status}
            )
        if self._approved_earlier_step(actions, request, principal):
            raise AuthorizationError("You already approved an earlier step of this claim.")

        self._claims.add_action(
            ApprovalAction(
                id=uuid.uuid4(),
                organization_id=org,
                approval_request_id=request.id,
                claim_id=claim.id,
                actor_user_id=principal.user_id,
                action=action.value,
                reason_code=reason_code.value if reason_code else None,
                comment=comment,
            )
        )
        request.status = ACTION_RESULT[action].value
        request.completed_by_user_id = principal.user_id
        request.completed_at = now
        step = {
            "approval_request_id": str(request.id),
            "submission_number": request.submission_number,
            "sequence": request.sequence,
            "level": request.level,
        }
        if action is ApprovalActionType.APPROVE:
            self._approve(claim, request, principal, step, request_id, now)
        elif action is ApprovalActionType.REJECT:
            transition(claim, ClaimStatus.REJECTED)
            claim.decided_at = now
            reason = {"reason_code": reason_code.value if reason_code else None}
            self._workflow.audit(
                claim, AuditAction.APPROVAL_REJECTED, principal, request_id, {**step, **reason}
            )
            self._workflow.audit(
                claim, AuditAction.EXPENSE_CLAIM_REJECTED, principal, request_id, reason
            )
            self._workflow.notify(
                claim, NotificationEvent.CLAIM_REJECTED, now, user_id=claim.employee_user_id
            )
        else:
            transition(claim, ClaimStatus.NEEDS_INFO)
            self._workflow.audit(
                claim, AuditAction.APPROVAL_INFO_REQUESTED, principal, request_id, step
            )
            self._workflow.audit(
                claim,
                AuditAction.EXPENSE_CLAIM_INFO_REQUESTED,
                principal,
                request_id,
                {"approval_request_id": str(request.id)},
            )
            self._workflow.notify(
                claim,
                NotificationEvent.INFO_REQUESTED,
                now,
                user_id=claim.employee_user_id,
                approval_request_id=request.id,
            )
        self._session.commit()
        return self._view(claim)

    def _approve(
        self,
        claim: ExpenseClaim,
        request: ApprovalRequest,
        principal: Principal,
        step: dict[str, Any],
        request_id: str | None,
        now: datetime,
    ) -> None:
        self._workflow.audit(claim, AuditAction.APPROVAL_APPROVED, principal, request_id, step)
        plan = [ApprovalLevel(level) for level in claim.approval_plan_json]
        following = next_step(plan, request.sequence)
        if following is not None:
            # Close this step before opening the next: one PENDING step per claim (index).
            self._session.flush()
            sequence, level = following
            self._workflow.open_step(
                claim, sequence, level, None, actor=principal, request_id=request_id, now=now
            )
            return
        transition(claim, ClaimStatus.APPROVED)
        claim.decided_at = now
        self._workflow.audit(
            claim,
            AuditAction.EXPENSE_CLAIM_APPROVED,
            principal,
            request_id,
            {"submission_number": claim.submission_number},
        )
        self._workflow.notify(
            claim, NotificationEvent.CLAIM_APPROVED, now, user_id=claim.employee_user_id
        )
        if self._export_adapter is not None:
            # Imported here: claim_exports builds on this module's workflow helpers.
            from app.services.claim_exports import queue_export

            queue_export(
                self._session,
                claim,
                self._export_adapter,
                actor_type=ActorType.USER,
                actor_id=principal.user_id,
                request_id=request_id,
                now=now,
            )

    def _approved_earlier_step(
        self,
        actions: Sequence[ApprovalAction],
        request: ApprovalRequest,
        principal: Principal,
    ) -> bool:
        """One person can't fill two steps of the same submission (e.g. a manager who also
        holds FINANCE approving both)."""
        earlier = {
            row.id
            for row in self._claims.requests(request.organization_id, request.claim_id)
            if row.submission_number == request.submission_number and row.id != request.id
        }
        return any(
            a.approval_request_id in earlier
            and a.actor_user_id == principal.user_id
            and a.action == ApprovalActionType.APPROVE.value
            for a in actions
        )

    def _view(self, claim: ExpenseClaim) -> ClaimView:
        return claim_view(self._claims, self._assessments, claim)
