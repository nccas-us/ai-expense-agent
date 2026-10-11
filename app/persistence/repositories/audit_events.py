import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.audit.events import EntityType
from app.persistence.models import AuditEvent


class AuditEventRepository:
    """Append and read only; there is intentionally no update or delete method."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def append(self, event: AuditEvent) -> None:
        self._session.add(event)

    def list_for_entity(
        self, organization_id: uuid.UUID, entity_type: EntityType, entity_id: uuid.UUID
    ) -> Sequence[AuditEvent]:
        return self._session.scalars(
            select(AuditEvent)
            .where(
                AuditEvent.organization_id == organization_id,
                AuditEvent.entity_type == entity_type,
                AuditEvent.entity_id == entity_id,
            )
            .order_by(AuditEvent.created_at, AuditEvent.id)
        ).all()
