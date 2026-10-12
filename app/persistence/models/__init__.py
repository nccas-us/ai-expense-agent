"""Importing this package registers every model on Base.metadata (used by Alembic)."""

from app.persistence.models.audit_event import AuditEvent
from app.persistence.models.processing_job import ProcessingJob
from app.persistence.models.receipt import Receipt
from app.persistence.models.receipt_extraction import ReceiptExtraction

__all__ = ["AuditEvent", "ProcessingJob", "Receipt", "ReceiptExtraction"]
