import logging

from app.integrations.notifications.base import Notification

logger = logging.getLogger("app.notifications")


class LogNotifier:
    """Development adapter: logs that a notification would be sent. IDs only."""

    def send(self, notification: Notification) -> None:
        recipient = (
            f"user={notification.recipient_user_id}"
            if notification.recipient_user_id is not None
            else f"role={notification.recipient_role}"
        )
        logger.info(
            "Notification %s %s to %s (claim=%s)",
            notification.notification_id,
            notification.event.value,
            recipient,
            notification.claim_id,
        )
