"""Export of approved claims to the accounting system (FR-011, ADR-016)."""

import uuid
from enum import StrEnum


class ExportJobStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    RETRY_WAIT = "RETRY_WAIT"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class ExportErrorCode(StrEnum):
    # The target was unreachable, timed out or rate limited. Retried.
    EXPORT_UNAVAILABLE = "EXPORT_UNAVAILABLE"
    # The target refused the claim (bad mapping, closed period, ...). Not retried.
    EXPORT_REJECTED = "EXPORT_REJECTED"
    LEASE_EXPIRED = "LEASE_EXPIRED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


def export_idempotency_key(claim_id: uuid.UUID) -> str:
    """Stable per claim and sent with every attempt, so the target can drop repeats. Unique
    per (organization, adapter): one claim is exported to each target at most once."""
    return f"expense-claim:{claim_id}"
