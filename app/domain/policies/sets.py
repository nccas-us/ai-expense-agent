from enum import StrEnum


class PolicySetStatus(StrEnum):
    """DRAFT -> ACTIVE -> RETIRED; a RETIRED set may be re-activated to roll back. At most one
    ACTIVE set per organization."""

    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    RETIRED = "RETIRED"
