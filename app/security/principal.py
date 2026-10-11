import uuid
from dataclasses import dataclass
from enum import StrEnum


class Role(StrEnum):
    EMPLOYEE = "EMPLOYEE"
    APPROVER = "APPROVER"
    FINANCE = "FINANCE"
    ADMIN = "ADMIN"
    AUDITOR = "AUDITOR"


@dataclass(frozen=True)
class Principal:
    """The authenticated caller. Organization and roles always come from here, never from
    request payloads (docs/SECURITY.md §2, Privilege Escalation)."""

    user_id: uuid.UUID
    organization_id: uuid.UUID
    roles: frozenset[Role]

    def has_role(self, role: Role) -> bool:
        return role in self.roles

    def has_any_role(self, roles: frozenset[Role]) -> bool:
        return not self.roles.isdisjoint(roles)
