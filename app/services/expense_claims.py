"""Expense reports and human approval (Phase 5, ADR-015, ADR-019).

An expense report (an `expense_claims` row) has a title, how the employee is reimbursed, and
one or more expenses (drafts, each with its receipt). The employee assembles it as DRAFT and
submits the whole report: submission requires every expense READY, one currency and complete
reimbursement details; it assesses every expense again, copies their values onto the items,
routes on the strictest outcome and opens the first approval step, all in one transaction.
Approvers decide on the whole report: APPROVED when the last step approves, REJECTED by any
rejection, NEEDS_INFO (report and expenses editable again) when an approver asks a question.
Every action is an immutable `approval_actions` row plus audit events, and notifications go
through the outbox.

Lock order: approver assignment, report (claim), drafts (by ID), approval request, export
job. Keep it, or submission, editing, approval and reassignment can deadlock. Submission
locks the assignment so a concurrent reassignment either sees the submitted report (and moves
its step) or waits for it.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final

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
    DraftInAnotherReport,
    DraftNotReady,
    InvalidStateTransition,
    NotFound,
    ReimbursementRequired,
    ReportCurrencyMixed,
    ReportEmpty,
    ReportLocked,
)
from app.domain.expenses.claims import ClaimStatus, can_transition, report_editable
from app.domain.expenses.decisions import Decision, DecisionReason, strictest
from app.domain.expenses.drafts import DraftStatus
from app.domain.expenses.reimbursement import Reimbursement, ReimbursementMethod
from app.domain.policies.rules import ApprovalLevel
from app.persistence.db import utcnow
from app.persistence.models import (
    ApprovalAction,
    ApprovalRequest,
    AuditEvent,
    ExpenseClaim,
    ExpenseClaimItem,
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
    can_create_expense_report,
    can_edit_expense_report,
    can_view_claim,
    can_view_claim_audit,
    can_view_claims_org_wide,
    can_view_reimbursement_details,
)
from app.security.principal import Principal, Role
from app.services.expense_assessments import AssessmentView, ExpenseAssessmentService

MAX_PAGE_SIZE = 100
MAX_ITEMS_PER_REPORT = 100


class _Unset:
    pass


UNSET: Final = _Unset()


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
    completed_by_user_id: uuid.UUID | None
    completed_at: datetime | None
    created_at: datetime
    actions: list[ApprovalActionView]


@dataclass(frozen=True)
class ClaimExportView:
    export_job_id: uuid.UUID
    adapter_type: str
    status: str
    external_reference: str | None
    last_error_code: str | None


@dataclass(frozen=True)
class AddressView:
    line1: str
    line2: str | None
    city: str
    state: str
    postal_code: str


@dataclass(frozen=True)
class ReimbursementView:
    method: ReimbursementMethod | None
    # Null for callers who may not see the details (approvers, auditors): they see the method.
    zelle_account: str | None
    check_payable_to: str | None
    check_address: AddressView | None
    details_visible: bool


@dataclass(frozen=True)
class ClaimItemView:
    draft_id: uuid.UUID
    receipt_id: uuid.UUID
    position: int
    merchant: str | None
    transaction_date: date | None
    amount: dict[str, str] | None
    category_id: uuid.UUID | None
    business_purpose: str | None
    project_code: str | None
    client_name: str | None
    # The draft's current status (NEEDS_INFO / READY), for assembling the report.
    draft_status: DraftStatus
    # From the latest submission's assessment of this expense.
    decision: Decision | None
    reason_codes: list[DecisionReason]
    assessment_id: uuid.UUID | None


@dataclass(frozen=True)
class ClaimView:
    claim_id: uuid.UUID
    employee_user_id: uuid.UUID
    title: str
    status: ClaimStatus
    submission_number: int
    reimbursement: ReimbursementView
    total: dict[str, str] | None
    item_count: int
    decision: Decision | None
    approval_plan: list[ApprovalLevel]
    routing_config_version: str | None
    items: list[ClaimItemView]
    # Only on single-report reads.
    approvals: list[ApprovalRequestView] | None
    export: ClaimExportView | None
    submitted_at: datetime | None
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
    title: str
    total: dict[str, str] | None
    item_count: int
    decision: Decision | None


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


def _money(amount: Decimal | None, currency: str | None) -> dict[str, str] | None:
    if amount is None or currency is None:
        return None
    return {"amount": str(amount), "currency": currency}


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
        # IDs, codes and versions only: no amounts, merchants, comments or payment details.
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
            f"Report cannot move from {current.value} to {target.value}.",
            details={"status": current.value},
        )
    claim.status = target.value


def _set_reimbursement(claim: ExpenseClaim, value: Reimbursement | None) -> None:
    address = value.check_address if value else None
    claim.reimbursement_method = value.method.value if value else None
    claim.zelle_account = value.zelle_account if value else None
    claim.check_payable_to = value.check_payable_to if value else None
    claim.check_address_line1 = address.line1 if address else None
    claim.check_address_line2 = address.line2 if address else None
    claim.check_city = address.city if address else None
    claim.check_state = address.state if address else None
    claim.check_postal_code = address.postal_code if address else None


def _reimbursement_fields(claim: ExpenseClaim) -> tuple[object, ...]:
    return (
        claim.reimbursement_method,
        claim.zelle_account,
        claim.check_payable_to,
        claim.check_address_line1,
        claim.check_address_line2,
        claim.check_city,
        claim.check_state,
        claim.check_postal_code,
    )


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

    # --- assembling -------------------------------------------------------------------------

    def create(
        self,
        principal: Principal,
        *,
        title: str,
        reimbursement: Reimbursement | None,
        request_id: str | None,
    ) -> ClaimView:
        if not can_create_expense_report(principal):
            raise AuthorizationError("Only employees create expense reports.")
        claim = ExpenseClaim(
            id=uuid.uuid4(),
            organization_id=principal.organization_id,
            employee_user_id=principal.user_id,
            title=title,
            status=ClaimStatus.DRAFT.value,
            submission_number=0,
        )
        _set_reimbursement(claim, reimbursement)
        self._claims.add(claim)
        self._session.flush()
        self._workflow.audit(
            claim,
            AuditAction.EXPENSE_REPORT_CREATED,
            principal,
            request_id,
            {"reimbursement_method": claim.reimbursement_method},
        )
        self._session.commit()
        return self._view(principal, claim)

    def update(
        self,
        principal: Principal,
        claim_id: uuid.UUID,
        *,
        title: str | _Unset = UNSET,
        reimbursement: Reimbursement | _Unset | None = UNSET,
        request_id: str | None,
    ) -> ClaimView:
        claim = self._editable(principal, claim_id)
        changed: list[str] = []
        if not isinstance(title, _Unset) and title != claim.title:
            claim.title = title
            changed.append("title")
        if not isinstance(reimbursement, _Unset):
            before = _reimbursement_fields(claim)
            _set_reimbursement(claim, reimbursement)
            if _reimbursement_fields(claim) != before:
                changed.append("reimbursement")
        if changed:
            self._workflow.audit(
                claim,
                AuditAction.EXPENSE_REPORT_UPDATED,
                principal,
                request_id,
                # Field names and the method only; never the account or address.
                {"changed_fields": changed, "reimbursement_method": claim.reimbursement_method},
            )
            self._session.commit()
        return self._view(principal, claim)

    def delete(self, principal: Principal, claim_id: uuid.UUID, *, request_id: str | None) -> None:
        """Only a report that was never submitted; its expenses become unassigned again."""
        claim = self._editable(principal, claim_id)
        if claim.status != ClaimStatus.DRAFT.value:
            raise ReportLocked("A submitted report can't be deleted.", details=self._lock(claim))
        for item in self._claims.items(claim.organization_id, claim.id):
            self._claims.delete_item(item)
        self._workflow.audit(claim, AuditAction.EXPENSE_REPORT_DELETED, principal, request_id, {})
        self._session.flush()
        self._claims.delete(claim)
        self._session.commit()

    def add_item(
        self,
        principal: Principal,
        claim_id: uuid.UUID,
        draft_id: uuid.UUID,
        *,
        request_id: str | None,
    ) -> ClaimView:
        claim = self._editable(principal, claim_id)
        org = claim.organization_id
        draft = self._drafts.get(org, draft_id, for_update=True)
        if draft is None or draft.employee_user_id != claim.employee_user_id:
            raise NotFound("Expense draft not found.")
        existing = self._claims.item_for_draft(org, draft.id)
        if existing is not None:
            if existing.claim_id == claim.id:
                return self._view(principal, claim)  # already here: idempotent
            raise DraftInAnotherReport(
                "This expense is already in another report.",
                details={"claim_id": str(existing.claim_id)},
            )
        items = self._claims.items(org, claim.id)
        if len(items) >= MAX_ITEMS_PER_REPORT:
            raise InvalidStateTransition(f"A report holds at most {MAX_ITEMS_PER_REPORT} expenses.")
        self._claims.add_item(
            ExpenseClaimItem(
                id=uuid.uuid4(),
                organization_id=org,
                claim_id=claim.id,
                draft_id=draft.id,
                receipt_id=draft.receipt_id,
                position=max((item.position for item in items), default=-1) + 1,
            )
        )
        self._workflow.audit(
            claim,
            AuditAction.EXPENSE_REPORT_ITEM_ADDED,
            principal,
            request_id,
            {"draft_id": str(draft.id)},
        )
        self._session.commit()
        return self._view(principal, claim)

    def remove_item(
        self,
        principal: Principal,
        claim_id: uuid.UUID,
        draft_id: uuid.UUID,
        *,
        request_id: str | None,
    ) -> ClaimView:
        claim = self._editable(principal, claim_id)
        item = self._claims.item_for_draft(claim.organization_id, draft_id)
        if item is None or item.claim_id != claim.id:
            raise NotFound("That expense is not in this report.")
        self._claims.delete_item(item)
        self._workflow.audit(
            claim,
            AuditAction.EXPENSE_REPORT_ITEM_REMOVED,
            principal,
            request_id,
            {"draft_id": str(draft_id)},
        )
        self._session.commit()
        return self._view(principal, claim)

    # --- submission -------------------------------------------------------------------------

    def submit(
        self,
        principal: Principal,
        claim_id: uuid.UUID,
        *,
        request_id: str | None,
        now: datetime | None = None,
    ) -> tuple[ClaimView, bool]:
        """Returns (report, changed). Idempotent: a report that is already pending or decided
        is returned unchanged."""
        now = now or utcnow()
        org = principal.organization_id
        found = self._visible(principal, claim_id)
        if not can_edit_expense_report(principal, found.employee_user_id):
            raise AuthorizationError("Only the employee who owns the report can submit it.")
        assignment = self._claims.get_assignment(org, found.employee_user_id, for_update=True)
        claim = self._claims.get(org, found.id, for_update=True)
        if claim is None:
            raise NotFound("Expense report not found.")
        if not report_editable(ClaimStatus(claim.status)):
            return self._view(principal, claim), False

        items = self._claims.items(org, claim.id)
        if not items:
            raise ReportEmpty("Add at least one expense before submitting.")
        if claim.reimbursement_method is None:
            raise ReimbursementRequired("Choose how you want to be reimbursed (Zelle or check).")
        drafts = {
            item.draft_id: self._drafts.get(org, item.draft_id, for_update=True)
            for item in sorted(items, key=lambda i: i.draft_id)
        }
        not_ready = sorted(
            str(draft_id)
            for draft_id, draft in drafts.items()
            if draft is None or draft.status != DraftStatus.READY.value
        )
        if not_ready:
            raise DraftNotReady(
                "Complete every expense before submitting.", details={"draft_ids": not_ready}
            )
        currencies = sorted(
            {draft.currency for draft in drafts.values() if draft and draft.currency}
        )
        if len(currencies) != 1:
            raise ReportCurrencyMixed(
                "All expenses in a report must use one currency.",
                details={"currencies": currencies},
            )
        if assignment is None:
            raise ApproverNotConfigured(
                "No approver is assigned to you yet; ask an administrator to assign one."
            )

        decisions: list[Decision] = []
        required: set[ApprovalLevel] = set()
        total = Decimal(0)
        for item in items:
            draft = drafts[item.draft_id]
            assert draft is not None  # noqa: S101 (checked above)
            recorded = self._assessments.record(principal, draft, request_id=request_id, now=now)
            assessment = recorded.assessment
            self._copy_draft(item, draft)
            item.assessment_id = assessment.id
            item.decision = assessment.decision
            decisions.append(Decision(assessment.decision))
            required.update(ApprovalLevel(level) for level in assessment.required_approvals_json)
            total += _required(draft.amount, "amount")

        decision = strictest(decisions)
        plan = plan_approvals(decision, sorted(required), self._routing)
        resubmission = claim.submission_number > 0
        transition(claim, ClaimStatus.PENDING_APPROVAL)
        claim.submission_number += 1
        claim.currency = currencies[0]
        claim.total_amount = total
        claim.decision = decision.value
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
                "submission_number": claim.submission_number,
                "resubmission": resubmission,
                "item_count": len(items),
                "assessment_ids": [str(item.assessment_id) for item in items],
                "decision": decision.value,
                "approval_plan": claim.approval_plan_json,
                "routing_config_version": self._routing.version,
                "reimbursement_method": claim.reimbursement_method,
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
        return self._view(principal, claim), True

    # --- reading ----------------------------------------------------------------------------

    def get(self, principal: Principal, claim_id: uuid.UUID) -> ClaimView:
        return self._view(principal, self._visible(principal, claim_id))

    def list_claims(
        self,
        principal: Principal,
        *,
        status: ClaimStatus | None,
        employee_user_id: uuid.UUID | None,
        limit: int,
        offset: int,
    ) -> list[ClaimView]:
        """Org-wide readers see every report (optionally one employee's); everyone else sees
        their own. Approvers find theirs through the inbox."""
        if not can_view_claims_org_wide(principal):
            if employee_user_id not in (None, principal.user_id):
                raise AuthorizationError("You can only list your own reports.")
            employee_user_id = principal.user_id
        rows = self._claims.list(
            principal.organization_id,
            employee_user_id=employee_user_id,
            status=status,
            limit=min(limit, MAX_PAGE_SIZE),
            offset=offset,
        )
        return [self._view(principal, row, detail=False) for row in rows]

    def item_assessment(
        self, principal: Principal, claim_id: uuid.UUID, draft_id: uuid.UUID
    ) -> AssessmentView:
        """The assessment of one expense in the report's latest submission (or the expense's
        latest assessment while the report is still being assembled)."""
        claim = self._visible(principal, claim_id)
        item = self._claims.item_for_draft(claim.organization_id, draft_id)
        if item is None or item.claim_id != claim.id:
            raise NotFound("That expense is not in this report.")
        if item.assessment_id is None:
            return self._assessments.latest(principal, item.draft_id)
        return self._assessments.view(principal, item.draft_id, item.assessment_id)

    def audit_events(self, principal: Principal, claim_id: uuid.UUID) -> list[AuditEventView]:
        claim = self._visible(principal, claim_id)
        if not can_view_claim_audit(principal):
            raise AuthorizationError("Audit history is visible to finance, admin and audit.")
        items = self._claims.items(claim.organization_id, claim.id)
        # The report's own events plus its expenses' and receipts': the full story (NFR-005).
        ids = [claim.id, *(i.draft_id for i in items), *(i.receipt_id for i in items)]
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
            for event in self._claims.audit_events(claim.organization_id, ids)
        ]

    # --- helpers ----------------------------------------------------------------------------

    def _copy_draft(self, item: ExpenseClaimItem, draft: ExpenseDraft) -> None:
        item.draft_version = draft.version
        item.merchant = _required(draft.merchant, "merchant")
        item.transaction_date = _required(draft.transaction_date, "transaction_date")
        item.amount = _required(draft.amount, "amount")
        item.currency = _required(draft.currency, "currency")
        item.category_id = _required(draft.category_id, "category")
        item.business_purpose = _required(draft.business_purpose, "business_purpose")
        item.project_code = draft.project_code
        item.client_name = draft.client_name

    def _visible(self, principal: Principal, claim_id: uuid.UUID) -> ExpenseClaim:
        return visible_claim(self._claims, principal, claim_id)

    def _editable(self, principal: Principal, claim_id: uuid.UUID) -> ExpenseClaim:
        found = self._visible(principal, claim_id)
        if not can_edit_expense_report(principal, found.employee_user_id):
            raise AuthorizationError("Only the employee who owns the report can change it.")
        claim = self._claims.get(principal.organization_id, found.id, for_update=True)
        if claim is None:
            raise NotFound("Expense report not found.")
        if not report_editable(ClaimStatus(claim.status)):
            raise ReportLocked(
                "The report was submitted and can't be changed now.", details=self._lock(claim)
            )
        return claim

    @staticmethod
    def _lock(claim: ExpenseClaim) -> dict[str, object]:
        return {"claim_id": str(claim.id), "claim_status": claim.status}

    def _view(self, principal: Principal, claim: ExpenseClaim, *, detail: bool = True) -> ClaimView:
        return claim_view(
            self._claims, self._assessment_rows, self._drafts, principal, claim, detail=detail
        )


def visible_claim(
    claims: ExpenseClaimRepository, principal: Principal, claim_id: uuid.UUID
) -> ExpenseClaim:
    claim = claims.get(principal.organization_id, claim_id)
    if claim is None or not can_view_claim(
        principal,
        claim.employee_user_id,
        claims.was_assigned(claim.organization_id, claim.id, principal.user_id),
    ):
        raise NotFound("Expense report not found.")
    return claim


def _reimbursement_view(principal: Principal, claim: ExpenseClaim) -> ReimbursementView:
    method = ReimbursementMethod(claim.reimbursement_method) if claim.reimbursement_method else None
    if not can_view_reimbursement_details(principal, claim.employee_user_id):
        return ReimbursementView(method, None, None, None, details_visible=False)
    address = (
        AddressView(
            line1=claim.check_address_line1 or "",
            line2=claim.check_address_line2,
            city=claim.check_city or "",
            state=claim.check_state or "",
            postal_code=claim.check_postal_code or "",
        )
        if claim.check_address_line1
        else None
    )
    return ReimbursementView(
        method, claim.zelle_account, claim.check_payable_to, address, details_visible=True
    )


def claim_view(
    claims: ExpenseClaimRepository,
    assessments: ExpenseAssessmentRepository,
    drafts: ExpenseDraftRepository,
    principal: Principal,
    claim: ExpenseClaim,
    *,
    detail: bool = True,
) -> ClaimView:
    org = claim.organization_id
    editable = report_editable(ClaimStatus(claim.status))
    rows = claims.items(org, claim.id)
    live = drafts.many(org, [row.draft_id for row in rows])
    items: list[ClaimItemView] = []
    for row in rows:
        draft = live.get(row.draft_id)
        # While the employee is assembling (or answering), show the drafts as they are now;
        # once submitted, show exactly what was submitted.
        source: ExpenseDraft | ExpenseClaimItem = draft if editable and draft else row
        assessment = assessments.get(org, row.assessment_id) if row.assessment_id else None
        items.append(
            ClaimItemView(
                draft_id=row.draft_id,
                receipt_id=row.receipt_id,
                position=row.position,
                merchant=source.merchant,
                transaction_date=source.transaction_date,
                amount=_money(source.amount, source.currency),
                category_id=source.category_id,
                business_purpose=source.business_purpose,
                project_code=source.project_code,
                client_name=source.client_name,
                draft_status=DraftStatus(draft.status) if draft else DraftStatus.NEEDS_INFO,
                decision=Decision(row.decision) if row.decision else None,
                reason_codes=[DecisionReason(c) for c in assessment.reason_codes_json]
                if assessment
                else [],
                assessment_id=row.assessment_id,
            )
        )
    if editable:
        amounts = [item.amount for item in items if item.amount]
        currencies = {a["currency"] for a in amounts}
        total = (
            {
                "amount": str(sum(Decimal(a["amount"]) for a in amounts)),
                "currency": currencies.pop(),
            }
            if amounts and len(currencies) == 1
            else None
        )
    else:
        total = _money(claim.total_amount, claim.currency)

    approvals: list[ApprovalRequestView] | None = None
    export_view: ClaimExportView | None = None
    if detail:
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
                completed_by_user_id=row.completed_by_user_id,
                completed_at=row.completed_at,
                created_at=row.created_at,
                actions=actions_by_request.get(row.id, []),
            )
            for row in claims.requests(org, claim.id)
        ]
        job = ExportJobRepository(claims.session).latest_for_claim(org, claim.id)
        if job is not None:
            export_view = ClaimExportView(
                export_job_id=job.id,
                adapter_type=job.adapter_type,
                status=job.status,
                external_reference=job.external_reference,
                last_error_code=job.last_error_code,
            )
    return ClaimView(
        claim_id=claim.id,
        employee_user_id=claim.employee_user_id,
        title=claim.title,
        status=ClaimStatus(claim.status),
        submission_number=claim.submission_number,
        reimbursement=_reimbursement_view(principal, claim),
        total=total,
        item_count=len(items),
        decision=Decision(claim.decision) if claim.decision else None,
        approval_plan=[ApprovalLevel(level) for level in claim.approval_plan_json or []],
        routing_config_version=claim.routing_config_version,
        items=items,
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
        self._drafts = ExpenseDraftRepository(session)
        self._workflow = ClaimWorkflow(session)

    def inbox(self, principal: Principal, *, limit: int = 50) -> list[InboxItemView]:
        rows = self._claims.inbox(
            principal.organization_id,
            user_id=principal.user_id,
            include_user=principal.has_role(Role.APPROVER),
            roles=[Role.FINANCE.value] if principal.has_role(Role.FINANCE) else [],
            limit=min(limit, MAX_PAGE_SIZE),
        )
        counts = self._claims.item_counts(principal.organization_id, [c.id for _, c in rows])
        return [
            InboxItemView(
                approval_request_id=request.id,
                claim_id=claim.id,
                level=ApprovalLevel(request.level),
                submission_number=request.submission_number,
                sequence=request.sequence,
                requested_at=request.created_at,
                employee_user_id=claim.employee_user_id,
                title=claim.title,
                total=_money(claim.total_amount, claim.currency),
                item_count=counts.get(claim.id, 0),
                decision=Decision(claim.decision) if claim.decision else None,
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
                return self._view(principal, claim)  # a retry of the action that closed it
            raise InvalidStateTransition(
                "This approval step is no longer pending.", details={"status": request.status}
            )
        if self._approved_earlier_step(actions, request, principal):
            raise AuthorizationError("You already approved an earlier step of this report.")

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
        return self._view(principal, claim)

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
        plan = [ApprovalLevel(level) for level in claim.approval_plan_json or []]
        following = next_step(plan, request.sequence)
        if following is not None:
            # Close this step before opening the next: one PENDING step per report (index).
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

    def _view(self, principal: Principal, claim: ExpenseClaim) -> ClaimView:
        return claim_view(self._claims, self._assessments, self._drafts, principal, claim)
