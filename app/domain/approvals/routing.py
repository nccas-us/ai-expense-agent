"""Approval routing and approver actions (FR-009, ADR-015).

Routing is deterministic: every claim needs its employee's assigned approver (MANAGER); a
FINANCE step follows when a policy rule requires finance approval or the assessment recommends
rejection. Nothing is auto-approved, whatever the assessment says: whether any claim may skip
human approval is an open product decision (REQUIREMENTS §6).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from app.domain.expenses.decisions import Decision
from app.domain.policies.rules import ApprovalLevel


class ApprovalRequestStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    INFO_REQUESTED = "INFO_REQUESTED"
    # Superseded: the employee's approver was reassigned while the step was open.
    CANCELLED = "CANCELLED"


class ApprovalActionType(StrEnum):
    APPROVE = "APPROVE"
    REJECT = "REJECT"
    REQUEST_INFO = "REQUEST_INFO"


ACTION_RESULT = {
    ApprovalActionType.APPROVE: ApprovalRequestStatus.APPROVED,
    ApprovalActionType.REJECT: ApprovalRequestStatus.REJECTED,
    ApprovalActionType.REQUEST_INFO: ApprovalRequestStatus.INFO_REQUESTED,
}


class RejectionReason(StrEnum):
    NOT_BUSINESS_RELATED = "NOT_BUSINESS_RELATED"
    POLICY_VIOLATION = "POLICY_VIOLATION"
    DUPLICATE = "DUPLICATE"
    INSUFFICIENT_DOCUMENTATION = "INSUFFICIENT_DOCUMENTATION"
    OTHER = "OTHER"


@dataclass(frozen=True)
class ApprovalRoutingConfig:
    version: str


DEFAULT_APPROVAL_ROUTING = ApprovalRoutingConfig(version="approval-routing-v1")


def plan_approvals(
    decision: Decision,
    required_approvals: Sequence[ApprovalLevel],
    config: ApprovalRoutingConfig = DEFAULT_APPROVAL_ROUTING,
) -> tuple[ApprovalLevel, ...]:
    """The ordered approval steps for a submission. Always starts with the manager."""
    del config  # one version so far; recorded on every claim
    steps = [ApprovalLevel.MANAGER]
    if ApprovalLevel.FINANCE in required_approvals or decision is Decision.REJECT_RECOMMENDATION:
        steps.append(ApprovalLevel.FINANCE)
    return tuple(steps)


def next_step(
    plan: Sequence[ApprovalLevel], completed_sequence: int
) -> tuple[int, ApprovalLevel] | None:
    """Sequence numbers start at 1. None when the completed step was the last."""
    if completed_sequence < len(plan):
        return completed_sequence + 1, plan[completed_sequence]
    return None
