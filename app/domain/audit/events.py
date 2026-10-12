from enum import StrEnum


class ActorType(StrEnum):
    USER = "USER"
    SYSTEM = "SYSTEM"
    AI = "AI"
    INTEGRATION = "INTEGRATION"


class AuditAction(StrEnum):
    RECEIPT_UPLOADED = "RECEIPT_UPLOADED"
    RECEIPT_EXTRACTED = "RECEIPT_EXTRACTED"
    RECEIPT_EXTRACTION_FAILED = "RECEIPT_EXTRACTION_FAILED"


class EntityType(StrEnum):
    RECEIPT = "RECEIPT"
