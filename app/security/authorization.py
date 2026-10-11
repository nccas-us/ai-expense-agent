"""Resource-level authorization rules. Organization scoping happens in repository queries;
these functions decide access *within* an organization."""

import uuid

from app.security.principal import Principal, Role

# Roles with organization-wide read access to receipts (docs/SECURITY.md §4). Approvers get
# access to specific claims via approval assignments in Phase 5, not blanket receipt access.
_ORG_WIDE_RECEIPT_READERS = frozenset({Role.FINANCE, Role.ADMIN, Role.AUDITOR})


def can_upload_receipt(principal: Principal) -> bool:
    return principal.has_role(Role.EMPLOYEE)


def can_view_receipt(principal: Principal, owner_user_id: uuid.UUID) -> bool:
    return principal.user_id == owner_user_id or principal.has_any_role(_ORG_WIDE_RECEIPT_READERS)
