from enum import StrEnum


class NotificationEvent(StrEnum):
    APPROVAL_REQUESTED = "APPROVAL_REQUESTED"
    INFO_REQUESTED = "INFO_REQUESTED"
    CLAIM_APPROVED = "CLAIM_APPROVED"
    CLAIM_REJECTED = "CLAIM_REJECTED"


class NotificationStatus(StrEnum):
    PENDING = "PENDING"
    SENT = "SENT"
    FAILED = "FAILED"
