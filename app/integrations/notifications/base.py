"""Notification port (FR-012, ADR-015). Adapters deliver a notification to a person or a role
pool; the application never depends on a specific channel (email, chat, ...).

A notification carries IDs and an event type only. Adapters fetch whatever they show through
authorized application services, so no claim content ever sits in the outbox or in logs.
"""

import uuid
from dataclasses import dataclass
from typing import Protocol

from app.domain.approvals.notifications import NotificationEvent


@dataclass(frozen=True)
class Notification:
    notification_id: uuid.UUID
    organization_id: uuid.UUID
    event: NotificationEvent
    # Exactly one of these is set.
    recipient_user_id: uuid.UUID | None
    recipient_role: str | None
    claim_id: uuid.UUID
    approval_request_id: uuid.UUID | None


class NotificationDeliveryError(Exception):
    """Delivery failed in a way worth retrying (channel down, rate limited). `code` is stable
    and safe to store."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Notifier(Protocol):
    """Delivery is at least once: a crash after sending but before recording it resends, so
    adapters should treat `notification_id` as an idempotency key."""

    def send(self, notification: Notification) -> None: ...
