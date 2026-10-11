import uuid

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.domain.audit.events import EntityType
from app.persistence.models import AuditEvent
from app.persistence.repositories.audit_events import AuditEventRepository

pytestmark = pytest.mark.postgres

ORG = uuid.uuid4()


def _append_event(engine: Engine, entity_id: uuid.UUID) -> uuid.UUID:
    event_id = uuid.uuid4()
    with Session(engine) as session:
        AuditEventRepository(session).append(
            AuditEvent(
                id=event_id,
                organization_id=ORG,
                actor_type="SYSTEM",
                actor_id=None,
                action="RECEIPT_UPLOADED",
                entity_type="RECEIPT",
                entity_id=entity_id,
                request_id=None,
                event_metadata={"k": "v"},
            )
        )
        session.commit()
    return event_id


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_events SET action = 'TAMPERED' WHERE id = :id",
        "UPDATE audit_events SET metadata_json = '{}'::jsonb WHERE id = :id",
        "DELETE FROM audit_events WHERE id = :id",
    ],
)
def test_database_rejects_mutation_of_audit_events(db_engine: Engine, statement: str) -> None:
    event_id = _append_event(db_engine, uuid.uuid4())

    with db_engine.connect() as connection, pytest.raises(DBAPIError, match="append-only"):
        connection.execute(text(statement), {"id": event_id})

    with db_engine.connect() as connection:
        action = connection.execute(
            text("SELECT action FROM audit_events WHERE id = :id"), {"id": event_id}
        ).scalar()
    assert action == "RECEIPT_UPLOADED"


def test_list_for_entity_is_org_scoped_and_ordered(db_engine: Engine) -> None:
    entity_id = uuid.uuid4()
    first = _append_event(db_engine, entity_id)
    second = _append_event(db_engine, entity_id)
    _append_event(db_engine, uuid.uuid4())  # unrelated entity

    with Session(db_engine) as session:
        repo = AuditEventRepository(session)
        events = repo.list_for_entity(ORG, EntityType.RECEIPT, entity_id)
        other_org = repo.list_for_entity(uuid.uuid4(), EntityType.RECEIPT, entity_id)

    assert [e.id for e in events] == [first, second]
    assert other_org == []
