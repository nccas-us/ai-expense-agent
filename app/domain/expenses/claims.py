"""Expense claim (expense report) lifecycle (FR-008, ADR-015, ADR-019).

A claim is an expense report: a title, how the employee is reimbursed, and one or more
expenses (drafts), each with its receipt. The employee assembles it as DRAFT and submits the
whole report; approvers decide on the whole report. After approval, the export states track
its transfer to the accounting system (ADR-016); a failed export can be retried.
"""

from enum import StrEnum


class ClaimStatus(StrEnum):
    # Being assembled by the employee; not yet submitted.
    DRAFT = "DRAFT"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    # An approver asked the employee a question; the report and its expenses are editable
    # again until resubmitted.
    NEEDS_INFO = "NEEDS_INFO"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPORT_PENDING = "EXPORT_PENDING"
    EXPORTED = "EXPORTED"
    EXPORT_FAILED = "EXPORT_FAILED"


_TRANSITIONS: dict[ClaimStatus, frozenset[ClaimStatus]] = {
    ClaimStatus.DRAFT: frozenset({ClaimStatus.PENDING_APPROVAL}),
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

# Where the employee may change the report and its expenses.
_EDITABLE = frozenset({ClaimStatus.DRAFT, ClaimStatus.NEEDS_INFO})


def can_transition(current: ClaimStatus, target: ClaimStatus) -> bool:
    return target in _TRANSITIONS[current]


def report_editable(status: ClaimStatus) -> bool:
    return status in _EDITABLE


def draft_editable(status: ClaimStatus | None) -> bool:
    """An expense is editable when it's in no report, or its report is editable."""
    return status is None or report_editable(status)
