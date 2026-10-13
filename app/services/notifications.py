"""Notification delivery from the outbox (Phase 5, ADR-015).

Notifications are written in the same transaction as the change they report, so a rolled-back
change never notifies anyone and a committed one always will. The worker delivers them here,
one at a time, holding the row lock (`FOR UPDATE SKIP LOCKED`) while the adapter sends, so two
workers never send the same row. Delivery is at least once: a crash between sending and
committing resends.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy.orm import Session, sessionmaker

from app.domain.approvals.notifications import NotificationEvent, NotificationStatus
from app.integrations.notifications.base import (
    Notification,
    NotificationDeliveryError,
    Notifier,
)
from app.persistence.db import utcnow
from app.persistence.models import NotificationOutbox
from app.persistence.repositories.expense_claims import ExpenseClaimRepository


@dataclass(frozen=True)
class NotificationPolicy:
    max_attempts: int = 5
    retry_base_seconds: int = 30


DEFAULT_NOTIFICATION_POLICY = NotificationPolicy()


class DeliveryOutcome(StrEnum):
    SENT = "SENT"
    RETRY_SCHEDULED = "RETRY_SCHEDULED"
    FAILED = "FAILED"


@dataclass(frozen=True)
class DeliveryResult:
    notification_id: uuid.UUID
    outcome: DeliveryOutcome
    error_code: str | None = None


def _message(row: NotificationOutbox) -> Notification:
    return Notification(
        notification_id=row.id,
        organization_id=row.organization_id,
        event=NotificationEvent(row.event_type),
        recipient_user_id=row.recipient_user_id,
        recipient_role=row.recipient_role,
        claim_id=row.claim_id,
        approval_request_id=row.approval_request_id,
    )


class NotificationDispatcher:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        notifier: Notifier,
        policy: NotificationPolicy = DEFAULT_NOTIFICATION_POLICY,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._session_factory = session_factory
        self._notifier = notifier
        self._policy = policy
        self._clock = clock

    def run_next(self) -> DeliveryResult | None:
        """Deliver one due notification. Returns None when nothing is due."""
        with self._session_factory() as session:
            now = self._clock()
            row = ExpenseClaimRepository(session).claim_due_notification(now)
            if row is None:
                return None
            row.attempt_count += 1
            try:
                self._notifier.send(_message(row))
            except NotificationDeliveryError as exc:
                result = self._failed(row, exc.code[:64], now)
            else:
                row.status = NotificationStatus.SENT.value
                row.sent_at = now
                row.last_error_code = None
                result = DeliveryResult(row.id, DeliveryOutcome.SENT)
            session.commit()
            return result

    def _failed(self, row: NotificationOutbox, code: str, now: datetime) -> DeliveryResult:
        row.last_error_code = code
        if row.attempt_count >= self._policy.max_attempts:
            row.status = NotificationStatus.FAILED.value
            return DeliveryResult(row.id, DeliveryOutcome.FAILED, code)
        delay = self._policy.retry_base_seconds * 2 ** (row.attempt_count - 1)
        row.available_at = now + timedelta(seconds=delay)
        return DeliveryResult(row.id, DeliveryOutcome.RETRY_SCHEDULED, code)
