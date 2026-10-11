import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.persistence.models import Receipt


class ReceiptRepository:
    """Every query takes organization_id: tenant scoping is not optional (ARCHITECTURE §9)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, receipt: Receipt) -> None:
        self._session.add(receipt)

    def get(self, organization_id: uuid.UUID, receipt_id: uuid.UUID) -> Receipt | None:
        return self._session.scalar(
            select(Receipt).where(
                Receipt.organization_id == organization_id, Receipt.id == receipt_id
            )
        )

    def get_by_idempotency_key(
        self, organization_id: uuid.UUID, owner_user_id: uuid.UUID, idempotency_key: str
    ) -> Receipt | None:
        return self._session.scalar(
            select(Receipt).where(
                Receipt.organization_id == organization_id,
                Receipt.owner_user_id == owner_user_id,
                Receipt.idempotency_key == idempotency_key,
            )
        )

    def find_earlier_with_sha256(self, receipt: Receipt) -> list[uuid.UUID]:
        """IDs of receipts in the same organization with identical content, uploaded before
        `receipt`. Bounded to earlier uploads so the answer for a given receipt never changes,
        which keeps idempotent replays returning the original result."""
        rows = self._session.scalars(
            select(Receipt.id)
            .where(
                Receipt.organization_id == receipt.organization_id,
                Receipt.sha256 == receipt.sha256,
                Receipt.id != receipt.id,
                Receipt.created_at <= receipt.created_at,
            )
            .order_by(Receipt.created_at, Receipt.id)
        )
        return list(rows)
