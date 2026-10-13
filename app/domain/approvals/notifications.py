from enum import StrEnum


class NotificationEvent(StrEnum):
    APPROVAL_REQUESTED = "APPROVAL_REQUESTED"
    INFO_REQUESTED = "INFO_REQUESTED"
    CLAIM_APPROVED = "CLAIM_APPROVED"
    CLAIM_REJECTED = "CLAIM_REJECTED"
    # To the FINANCE pool: an approved claim could not be exported (FR-012).
    EXPORT_FAILED = "EXPORT_FAILED"


class NotificationStatus(StrEnum):
    PENDING = "PENDING"
    SENT = "SENT"
    FAILED = "FAILED"
