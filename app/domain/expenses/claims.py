"""Expense claim lifecycle (FR-008, ADR-015).

A claim is the submitted form of a READY draft. Draft states (NEEDS_INFO, READY) live on the
draft; claim states start at submission. After approval, the export states track the claim's
transfer to the accounting system (ADR-016); a failed export can be retried.
"""

from enum import StrEnum


class ClaimStatus(StrEnum):
    PENDING_APPROVAL = "PENDING_APPROVAL"
    # An approver asked the employee a question; the draft is editable again until resubmitted.
    NEEDS_INFO = "NEEDS_INFO"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPORT_PENDING = "EXPORT_PENDING"
    EXPORTED = "EXPORTED"
    EXPORT_FAILED = "EXPORT_FAILED"


# None is "no claim yet".
_TRANSITIONS: dict[ClaimStatus | None, frozenset[ClaimStatus]] = {
    None: frozenset({ClaimStatus.PENDING_APPROVAL}),
    ClaimStatus.PENDING_APPROVAL: frozenset(
        {ClaimStatus.NEEDS_INFO, ClaimStatus.APPROVED, ClaimStatus.REJECTED}
    ),
    ClaimStatus.NEEDS_INFO: frozenset({ClaimStatus.PENDING_APPROVAL}),
    ClaimStatus.APPROVED: frozenset({ClaimStatus.EXPORT_PENDING}),
    ClaimStatus.REJECTED: frozenset(),
    ClaimStatus.EXPORT_PENDING: frozenset({ClaimStatus.EXPORTED, ClaimStatus.EXPORT_FAILED}),
    ClaimStatus.EXPORTED: frozenset(),
    ClaimStatus.EXPORT_FAILED: frozenset({ClaimStatus.EXPORT_PENDING}),
}


def can_transition(current: ClaimStatus | None, target: ClaimStatus) -> bool:
    return target in _TRANSITIONS[current]


def draft_editable(status: ClaimStatus | None) -> bool:
    """The employee may edit the draft before submission and while a question is open."""
    return status is None or status is ClaimStatus.NEEDS_INFO
