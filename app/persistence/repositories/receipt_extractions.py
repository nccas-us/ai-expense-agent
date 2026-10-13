import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.persistence.models import ReceiptExtraction


class ReceiptExtractionRepository:
    """Insert and read only; extractions are immutable evidence."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, extraction: ReceiptExtraction) -> None:
        self._session.add(extraction)

    def get(self, organization_id: uuid.UUID, extraction_id: uuid.UUID) -> ReceiptExtraction | None:
        return self._session.scalar(
            select(ReceiptExtraction).where(
                ReceiptExtraction.organization_id == organization_id,
                ReceiptExtraction.id == extraction_id,
            )
        )

    def get_latest_for_receipt(
        self, organization_id: uuid.UUID, receipt_id: uuid.UUID
    ) -> ReceiptExtraction | None:
        return self._session.scalar(
            select(ReceiptExtraction)
            .where(
                ReceiptExtraction.organization_id == organization_id,
                ReceiptExtraction.receipt_id == receipt_id,
            )
            .order_by(ReceiptExtraction.created_at.desc(), ReceiptExtraction.id.desc())
            .limit(1)
        )
