import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.approvals.routing import (
    ApprovalActionType,
    ApprovalRequestStatus,
    RejectionReason,
)
from app.domain.expenses.claims import ClaimStatus
from app.domain.expenses.decisions import Decision
from app.domain.expenses.reimbursement import ReimbursementMethod
from app.domain.policies.rules import ApprovalLevel
from app.persistence.db import Base, utcnow


def _values(enum: type[Any]) -> str:
    return ", ".join(f"'{member.value}'" for member in enum)


class ApproverAssignment(Base):
    """Who approves an employee's claims (their manager). Organization configuration, set by
    an admin; never taken from a request payload."""

    __tablename__ = "approver_assignments"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "employee_user_id", name="uq_approver_assignments_org_employee"
        ),
        # Nobody approves their own expenses.
        CheckConstraint("employee_user_id <> approver_user_id", name="not_self"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    employee_user_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    approver_user_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    updated_by_user_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ExpenseClaim(Base):
    """An expense report (ADR-019): a title, how the employee is reimbursed, and one or more
    expenses (`expense_claim_items`). Assembled as DRAFT, then submitted, approved and exported
    as a whole. A resubmission after a question bumps `submission_number`.

    The reimbursement columns are personal financial data: shown only to the employee,
    finance and admin, never audited or exported (ADR-019)."""

    __tablename__ = "expense_claims"
    __table_args__ = (
        Index(
            "ix_expense_claims_org_employee_created_at",
            "organization_id",
            "employee_user_id",
            "created_at",
        ),
        Index("ix_expense_claims_org_status_created_at", "organization_id", "status", "created_at"),
        CheckConstraint(f"status IN ({_values(ClaimStatus)})", name="status_valid"),
        CheckConstraint(f"decision IN ({_values(Decision)})", name="decision_valid"),
        CheckConstraint("submission_number >= 0", name="submission_number_non_negative"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_iso"),
        CheckConstraint(
            "total_amount IS NULL OR (total_amount > 0 AND scale(total_amount) <= 4)",
            name="total_amount_valid",
        ),
        CheckConstraint(
            f"reimbursement_method IN ({_values(ReimbursementMethod)})",
            name="reimbursement_method_valid",
        ),
        # Submitted reports always carry their totals and routing.
        CheckConstraint(
            "status = 'DRAFT' OR (submitted_at IS NOT NULL AND total_amount IS NOT NULL "
            "AND currency IS NOT NULL AND decision IS NOT NULL AND approval_plan_json IS NOT NULL)",
            name="submitted_has_totals",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    employee_user_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    title: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(32))
    # 0 until the first submission.
    submission_number: Mapped[int] = mapped_column(Integer)

    reimbursement_method: Mapped[str | None] = mapped_column(String(16))
    zelle_account: Mapped[str | None] = mapped_column(String(254))
    check_payable_to: Mapped[str | None] = mapped_column(String(200))
    check_address_line1: Mapped[str | None] = mapped_column(String(200))
    check_address_line2: Mapped[str | None] = mapped_column(String(200))
    check_city: Mapped[str | None] = mapped_column(String(100))
    check_state: Mapped[str | None] = mapped_column(String(2))
    check_postal_code: Mapped[str | None] = mapped_column(String(10))

    # Set at submission: the report's single currency, its total, the strictest decision of
    # its expenses' assessments, and the ordered approval levels.
    currency: Mapped[str | None] = mapped_column(String(3))
    total_amount: Mapped[Decimal | None] = mapped_column(Numeric())
    decision: Mapped[str | None] = mapped_column(String(32))
    approval_plan_json: Mapped[list[str] | None] = mapped_column(JSONB)
    routing_config_version: Mapped[str | None] = mapped_column(String(64))

    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When the report reached APPROVED or REJECTED.
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ExpenseClaimItem(Base):
    """One expense of a report. A draft belongs to at most one report. Until submission the
    item only links the draft; submission copies the draft's values and records the
    assessment it ran, so what was approved stays fixed even if the draft changes later."""

    __tablename__ = "expense_claim_items"
    __table_args__ = (
        UniqueConstraint("draft_id", name="uq_expense_claim_items_draft_id"),
        Index("ix_expense_claim_items_claim_position", "claim_id", "position"),
        CheckConstraint(f"decision IN ({_values(Decision)})", name="decision_valid"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_iso"),
        CheckConstraint(
            "amount IS NULL OR (amount > 0 AND abs(amount) < 1e12 AND scale(amount) <= 4)",
            name="amount_valid",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    claim_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("expense_claims.id"))
    draft_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("expense_drafts.id"))
    receipt_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("receipts.id"))
    position: Mapped[int] = mapped_column(Integer)
    # Copied at submission.
    draft_version: Mapped[int | None] = mapped_column(Integer)
    assessment_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("expense_assessments.id")
    )
    decision: Mapped[str | None] = mapped_column(String(32))
    merchant: Mapped[str | None] = mapped_column(String(200))
    transaction_date: Mapped[date | None] = mapped_column(Date)
    amount: Mapped[Decimal | None] = mapped_column(Numeric())
    currency: Mapped[str | None] = mapped_column(String(3))
    category_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("expense_categories.id"))
    business_purpose: Mapped[str | None] = mapped_column(String(500))
    project_code: Mapped[str | None] = mapped_column(String(64))
    client_name: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ApprovalRequest(Base):
    """One approval step of one submission of a report. Assigned to a person (MANAGER) or to
    a role pool (FINANCE). Steps open one at a time, so a report has at most one PENDING step."""

    __tablename__ = "approval_requests"
    __table_args__ = (
        Index(
            "uq_approval_requests_one_pending_per_claim",
            "claim_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
        ),
        Index(
            "ix_approval_requests_org_approver_status",
            "organization_id",
            "approver_user_id",
            "status",
        ),
        Index("ix_approval_requests_org_role_status", "organization_id", "approver_role", "status"),
        Index("ix_approval_requests_claim", "claim_id", "submission_number", "sequence"),
        CheckConstraint(f"status IN ({_values(ApprovalRequestStatus)})", name="status_valid"),
        CheckConstraint(f"level IN ({_values(ApprovalLevel)})", name="level_valid"),
        CheckConstraint(
            "(approver_user_id IS NULL) <> (approver_role IS NULL)", name="one_assignee"
        ),
        CheckConstraint("approver_role IN ('FINANCE')", name="approver_role_valid"),
        CheckConstraint("sequence >= 1", name="sequence_positive"),
        CheckConstraint(
            "(status = 'PENDING') = (completed_at IS NULL)", name="completed_unless_pending"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    claim_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("expense_claims.id"))
    submission_number: Mapped[int] = mapped_column(Integer)
    sequence: Mapped[int] = mapped_column(Integer)
    level: Mapped[str] = mapped_column(String(16))
    approver_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    approver_role: Mapped[str | None] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))
    completed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ApprovalAction(Base):
    """An approver's decision with their comment. Immutable (trigger)."""

    __tablename__ = "approval_actions"
    __table_args__ = (
        Index("ix_approval_actions_claim_created_at", "claim_id", "created_at"),
        CheckConstraint(f"action IN ({_values(ApprovalActionType)})", name="action_valid"),
        CheckConstraint(f"reason_code IN ({_values(RejectionReason)})", name="reason_code_valid"),
        CheckConstraint(
            "(action = 'REJECT') = (reason_code IS NOT NULL)", name="reason_only_on_reject"
        ),
        CheckConstraint(
            "action <> 'REQUEST_INFO' OR comment IS NOT NULL", name="question_has_text"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    approval_request_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("approval_requests.id"))
    claim_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("expense_claims.id"))
    actor_user_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    action: Mapped[str] = mapped_column(String(16))
    reason_code: Mapped[str | None] = mapped_column(String(32))
    comment: Mapped[str | None] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
