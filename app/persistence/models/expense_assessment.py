import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.audit.events import ActorType
from app.domain.expenses.decisions import Decision
from app.domain.expenses.duplicates import DuplicateStrength
from app.domain.policies.rules import ApprovalLevel, RuleResult, RuleType
from app.persistence.db import Base, utcnow


def _values(enum: type[Any]) -> str:
    return ", ".join(f"'{member.value}'" for member in enum)


class ExpenseAssessment(Base):
    """Policy evaluation, duplicate check and decision for one draft version (FR-005..007).
    Immutable (trigger). Together with the draft revision of the same version and the
    immutable policy rules, it reconstructs why the decision was made (NFR-005)."""

    __tablename__ = "expense_assessments"
    __table_args__ = (
        Index(
            "ix_expense_assessments_org_draft_created_at",
            "organization_id",
            "draft_id",
            "created_at",
        ),
        CheckConstraint(f"decision IN ({_values(Decision)})", name="decision_valid"),
        CheckConstraint(f"policy_status IN ({_values(RuleResult)})", name="policy_status_valid"),
        CheckConstraint(
            "(policy_set_id IS NULL) = (policy_status IS NULL)", name="policy_status_has_set"
        ),
        CheckConstraint(f"actor_type IN ({_values(ActorType)})", name="actor_type_valid"),
        CheckConstraint("draft_version >= 1", name="draft_version_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    draft_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("expense_drafts.id"))
    draft_version: Mapped[int] = mapped_column(Integer)
    # Null when the organization had no active policy set (the decision is then REVIEW).
    policy_set_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("policy_sets.id"))
    policy_status: Mapped[str | None] = mapped_column(String(8))
    decision: Mapped[str] = mapped_column(String(32))
    reason_codes_json: Mapped[list[str]] = mapped_column(JSONB)
    required_approvals_json: Mapped[list[str]] = mapped_column(JSONB)
    # The UTC date the age and date rules were evaluated against.
    evaluation_date: Mapped[date] = mapped_column(Date)
    decision_config_version: Mapped[str] = mapped_column(String(64))
    duplicate_config_version: Mapped[str] = mapped_column(String(64))
    actor_type: Mapped[str] = mapped_column(String(16))
    actor_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PolicyRuleResult(Base):
    """One rule's outcome within an assessment. Immutable (trigger). `rule_code` and
    `rule_type` are copied so results read on their own."""

    __tablename__ = "policy_rule_results"
    __table_args__ = (
        UniqueConstraint(
            "assessment_id", "policy_rule_id", name="uq_policy_rule_results_assessment_rule"
        ),
        CheckConstraint(f"result IN ({_values(RuleResult)})", name="result_valid"),
        CheckConstraint(f"rule_type IN ({_values(RuleType)})", name="rule_type_valid"),
        CheckConstraint(
            f"approval_level IN ({_values(ApprovalLevel)})", name="approval_level_valid"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    assessment_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("expense_assessments.id"))
    policy_rule_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("policy_rules.id"))
    position: Mapped[int] = mapped_column(Integer)
    rule_code: Mapped[str] = mapped_column(String(64))
    rule_type: Mapped[str] = mapped_column(String(32))
    result: Mapped[str] = mapped_column(String(8))
    reason_code: Mapped[str] = mapped_column(String(64))
    message: Mapped[str] = mapped_column(String(300))
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    approval_level: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DuplicateFinding(Base):
    """An earlier draft that matched, with the signals that matched. Immutable (trigger).
    Dismissing or confirming a finding is a reviewer action (Phase 5), recorded separately."""

    __tablename__ = "duplicate_findings"
    __table_args__ = (
        UniqueConstraint(
            "assessment_id", "candidate_draft_id", name="uq_duplicate_findings_assessment_cand"
        ),
        Index("ix_duplicate_findings_org_candidate", "organization_id", "candidate_draft_id"),
        CheckConstraint(f"strength IN ({_values(DuplicateStrength)})", name="strength_valid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    assessment_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("expense_assessments.id"))
    draft_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("expense_drafts.id"))
    candidate_draft_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("expense_drafts.id"))
    position: Mapped[int] = mapped_column(Integer)
    strength: Mapped[str] = mapped_column(String(16))
    signals_json: Mapped[list[str]] = mapped_column(JSONB)
    day_difference: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
