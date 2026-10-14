"""Resource-level authorization rules. Organization scoping happens in repository queries;
these functions decide access *within* an organization."""

import uuid

from app.security.principal import Principal, Role

# Roles with organization-wide read access to receipts (docs/SECURITY.md §4). Approvers get
# access to specific claims via approval assignments in Phase 5, not blanket receipt access.
_ORG_WIDE_RECEIPT_READERS = frozenset({Role.FINANCE, Role.ADMIN, Role.AUDITOR})


def can_upload_receipt(principal: Principal) -> bool:
    return principal.has_role(Role.EMPLOYEE)


def can_view_receipt(
    principal: Principal, owner_user_id: uuid.UUID, *, assigned_approver: bool = False
) -> bool:
    """`assigned_approver`: an approval step of the receipt's claim was assigned to the
    caller. They read the evidence they decide on (receipt, extraction, draft), nothing else
    of the employee's (ADR-018)."""
    return (
        principal.user_id == owner_user_id
        or principal.has_any_role(_ORG_WIDE_RECEIPT_READERS)
        or assigned_approver
    )


def can_view_receipt_org_wide(principal: Principal) -> bool:
    return principal.has_any_role(_ORG_WIDE_RECEIPT_READERS)


def can_view_expense_draft(
    principal: Principal, employee_user_id: uuid.UUID, *, assigned_approver: bool = False
) -> bool:
    # Same audience as the receipt the draft was made from.
    return can_view_receipt(principal, employee_user_id, assigned_approver=assigned_approver)


def can_edit_expense_draft(principal: Principal, employee_user_id: uuid.UUID) -> bool:
    """Only the employee the expense belongs to corrects it; reviewers act through approvals
    (Phase 5), never by editing the employee's draft."""
    return principal.user_id == employee_user_id and principal.has_role(Role.EMPLOYEE)


def can_manage_expense_categories(principal: Principal) -> bool:
    return principal.has_role(Role.ADMIN)


# Category configuration (including merchant mappings) is readable by those who review it.
_CATEGORY_CONFIGURATION_READERS = frozenset({Role.ADMIN, Role.FINANCE, Role.AUDITOR})


def can_view_merchant_mappings(principal: Principal) -> bool:
    return principal.has_any_role(_CATEGORY_CONFIGURATION_READERS)


def can_manage_policy_sets(principal: Principal) -> bool:
    return principal.has_role(Role.ADMIN)


def can_view_policy_sets(principal: Principal) -> bool:
    # Employees see the rules that apply to them through their assessments' results.
    return principal.has_any_role(_CATEGORY_CONFIGURATION_READERS)


# Assessing writes evidence, so read-only auditors can't trigger it.
_ORG_WIDE_ASSESSORS = frozenset({Role.FINANCE, Role.ADMIN})


def can_assess_expense_draft(principal: Principal, employee_user_id: uuid.UUID) -> bool:
    """The owning employee (to see what a submission would face) and finance or admin (to
    re-check a draft). Callers check `can_view_expense_draft` first."""
    return can_edit_expense_draft(principal, employee_user_id) or principal.has_any_role(
        _ORG_WIDE_ASSESSORS
    )


def can_manage_approver_assignments(principal: Principal) -> bool:
    return principal.has_role(Role.ADMIN)


def can_view_approver_assignments(principal: Principal) -> bool:
    return principal.has_any_role(_CATEGORY_CONFIGURATION_READERS)


def can_create_expense_report(principal: Principal) -> bool:
    return principal.has_role(Role.EMPLOYEE)


def can_edit_expense_report(principal: Principal, employee_user_id: uuid.UUID) -> bool:
    """Only the employee the report belongs to assembles, changes and submits it."""
    return can_edit_expense_draft(principal, employee_user_id)


# Who pays the employee: the account and mailing address are visible to them only (ADR-019).
_PAYERS = frozenset({Role.FINANCE, Role.ADMIN})


def can_view_reimbursement_details(principal: Principal, employee_user_id: uuid.UUID) -> bool:
    return principal.user_id == employee_user_id or principal.has_any_role(_PAYERS)


def can_view_claims_org_wide(principal: Principal) -> bool:
    return principal.has_any_role(_ORG_WIDE_RECEIPT_READERS)


def can_view_claim(
    principal: Principal, employee_user_id: uuid.UUID, assigned_approver: bool
) -> bool:
    """The owner, org-wide readers, and anyone a step of the claim was ever assigned to (they
    keep read access to what they decided on)."""
    return (
        principal.user_id == employee_user_id
        or can_view_claims_org_wide(principal)
        or assigned_approver
    )


def can_act_on_approval(
    principal: Principal,
    *,
    employee_user_id: uuid.UUID,
    approver_user_id: uuid.UUID | None,
    approver_role: str | None,
) -> bool:
    """Approval authority comes from the assignment on the request plus the caller's role,
    never from the request payload. Nobody acts on their own claim (segregation of duties)."""
    if principal.user_id == employee_user_id:
        return False
    if approver_user_id is not None:
        return principal.user_id == approver_user_id and principal.has_role(Role.APPROVER)
    return approver_role == Role.FINANCE.value and principal.has_role(Role.FINANCE)


def can_view_claim_audit(principal: Principal) -> bool:
    return can_view_claims_org_wide(principal)


# Export moves money-relevant data into the books: finance and admin only.
_EXPORTERS = frozenset({Role.FINANCE, Role.ADMIN})


def can_request_export(principal: Principal) -> bool:
    return principal.has_any_role(_EXPORTERS)


def can_view_exports(principal: Principal) -> bool:
    return can_view_claims_org_wide(principal)


def can_manage_users(principal: Principal) -> bool:
    """Invite, change roles, disable, issue reset links (ADR-020)."""
    return principal.has_role(Role.ADMIN)


def can_view_users(principal: Principal) -> bool:
    # Finance and audit see who exists (to read approval history and assign approvers);
    # they can't change anyone.
    return principal.has_any_role(frozenset({Role.ADMIN, Role.FINANCE, Role.AUDITOR}))
