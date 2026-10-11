from enum import StrEnum


class JobType(StrEnum):
    RECEIPT_EXTRACTION = "RECEIPT_EXTRACTION"


class JobStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    RETRY_WAIT = "RETRY_WAIT"
