from enum import StrEnum


class ActorType(StrEnum):
    USER = "USER"
    SYSTEM = "SYSTEM"
    AI = "AI"
    INTEGRATION = "INTEGRATION"


class AuditAction(StrEnum):
    RECEIPT_UPLOADED = "RECEIPT_UPLOADED"


class EntityType(StrEnum):
    RECEIPT = "RECEIPT"
