"""Receipt intake and read use cases (Phase 1).

Upload flow: authorize -> bounded read -> magic-byte validation -> SHA-256 -> idempotency
lookup -> write-once object store -> one transaction for receipt + processing job + audit
event. The object is written before the transaction so a committed receipt always has its
artifact; if the transaction fails the object is removed.
"""

import hashlib
import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, BinaryIO

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domain.audit.events import ActorType, AuditAction, EntityType
from app.domain.errors import (
    AuthorizationError,
    EmptyReceipt,
    ExtractionNotAvailable,
    IdempotencyKeyReused,
    NotFound,
    ReceiptTooLarge,
    StorageUnavailable,
)
from app.domain.processing.jobs import JobStatus, JobType
from app.domain.receipts.file_types import SIGNATURE_BYTES, ReceiptFileType, validate_receipt_file
from app.domain.receipts.statuses import UploadStatus
from app.integrations.storage.base import ObjectNotFound, ObjectStorage, ObjectStorageError
from app.persistence.models import AuditEvent, ProcessingJob, Receipt
from app.persistence.repositories.audit_events import AuditEventRepository
from app.persistence.repositories.expense_claims import ExpenseClaimRepository
from app.persistence.repositories.expense_drafts import ExpenseDraftRepository
from app.persistence.repositories.processing_jobs import ProcessingJobRepository
from app.persistence.repositories.receipt_extractions import ReceiptExtractionRepository
from app.persistence.repositories.receipts import ReceiptRepository
from app.security.authorization import can_upload_receipt, can_view_receipt
from app.security.principal import Principal

logger = logging.getLogger(__name__)

_READ_CHUNK_BYTES = 64 * 1024


@dataclass(frozen=True)
class ReceiptUpload:
    receipt_id: uuid.UUID
    processing_job_id: uuid.UUID
    processing_status: JobStatus
    exact_duplicate_detected: bool
    replayed: bool


@dataclass(frozen=True)
class ProcessingJobView:
    job_id: uuid.UUID
    job_type: JobType
    status: JobStatus
    attempt_count: int
    last_error_code: str | None


@dataclass(frozen=True)
class ReceiptView:
    receipt_id: uuid.UUID
    owner_user_id: uuid.UUID
    content_type: ReceiptFileType
    size_bytes: int
    sha256: str
    upload_status: UploadStatus
    created_at: datetime
    processing: ProcessingJobView
    # Set once extraction succeeded (the worker creates the draft in the same transaction).
    expense_draft_id: uuid.UUID | None


@dataclass(frozen=True)
class ExtractionView:
    """Latest extraction, as stored. Amounts are Decimal strings; JSON fields are already
    sanitized (redacted card data, no raw provider payload)."""

    extraction_id: uuid.UUID
    receipt_id: uuid.UUID
    status: str
    merchant: str | None
    transaction_date: date | None
    total: dict[str, str] | None
    tax: dict[str, str] | None
    tip: dict[str, str] | None
    receipt_number: str | None
    payment_hint: str | None
    line_items: list[dict[str, Any]]
    confidence: dict[str, float]
    issues: list[dict[str, Any]]
    provider: str
    model: str
    prompt_version: str
    validation_config_version: str
    created_at: datetime


def read_bounded(stream: BinaryIO, max_bytes: int) -> bytes:
    """Read at most `max_bytes`, failing as soon as the limit is crossed rather than after
    buffering an arbitrarily large upload."""
    buffer = bytearray()
    while chunk := stream.read(_READ_CHUNK_BYTES):
        buffer.extend(chunk)
        if len(buffer) > max_bytes:
            raise ReceiptTooLarge(
                "Receipt file exceeds the maximum upload size.", details={"max_bytes": max_bytes}
            )
    return bytes(buffer)


def _object_key(organization_id: uuid.UUID, receipt_id: uuid.UUID) -> str:
    # Organization-scoped and random (server-generated UUID); never derived from the filename.
    return f"organizations/{organization_id}/receipts/{receipt_id}"


class ReceiptIntakeService:
    def __init__(self, session: Session, storage: ObjectStorage, max_upload_bytes: int) -> None:
        self._session = session
        self._storage = storage
        self._max_upload_bytes = max_upload_bytes
        self._receipts = ReceiptRepository(session)
        self._jobs = ProcessingJobRepository(session)
        self._audit = AuditEventRepository(session)

    def upload(
        self,
        principal: Principal,
        stream: BinaryIO,
        *,
        declared_content_type: str | None,
        filename: str | None,
        idempotency_key: str | None,
        request_id: str | None,
    ) -> ReceiptUpload:
        if not can_upload_receipt(principal):
            raise AuthorizationError("Only employees can upload receipts.")

        data = read_bounded(stream, self._max_upload_bytes)
        if not data:
            raise EmptyReceipt("Receipt file is empty.")
        file_type = validate_receipt_file(data[:SIGNATURE_BYTES], declared_content_type, filename)
        sha256 = hashlib.sha256(data).hexdigest()

        if idempotency_key is not None:
            existing = self._receipts.get_by_idempotency_key(
                principal.organization_id, principal.user_id, idempotency_key
            )
            if existing is not None:
                return self._replay(existing, sha256)

        receipt_id = uuid.uuid4()
        object_key = _object_key(principal.organization_id, receipt_id)
        try:
            self._storage.put(object_key, data, file_type.value)
        except (ObjectStorageError, OSError) as exc:
            raise StorageUnavailable("Receipt storage is unavailable.") from exc

        try:
            return self._persist_new(
                principal,
                receipt_id,
                object_key,
                file_type,
                data,
                sha256,
                idempotency_key,
                request_id,
            )
        except IntegrityError:
            self._session.rollback()
            self._discard_object(object_key)
            # A concurrent request with the same key won the insert race; return its result.
            if idempotency_key is not None:
                winner = self._receipts.get_by_idempotency_key(
                    principal.organization_id, principal.user_id, idempotency_key
                )
                if winner is not None:
                    return self._replay(winner, sha256)
            raise
        except Exception:
            self._session.rollback()
            self._discard_object(object_key)
            raise

    def _persist_new(
        self,
        principal: Principal,
        receipt_id: uuid.UUID,
        object_key: str,
        file_type: ReceiptFileType,
        data: bytes,
        sha256: str,
        idempotency_key: str | None,
        request_id: str | None,
    ) -> ReceiptUpload:
        receipt = Receipt(
            id=receipt_id,
            organization_id=principal.organization_id,
            owner_user_id=principal.user_id,
            object_key=object_key,
            content_type=file_type.value,
            size_bytes=len(data),
            sha256=sha256,
            upload_status=UploadStatus.STORED.value,
            idempotency_key=idempotency_key,
        )
        self._receipts.add(receipt)
        self._session.flush()

        duplicate_of = self._receipts.find_earlier_with_sha256(receipt)
        job = ProcessingJob(
            id=uuid.uuid4(),
            organization_id=principal.organization_id,
            job_type=JobType.RECEIPT_EXTRACTION.value,
            entity_id=receipt.id,
            status=JobStatus.PENDING.value,
            attempt_count=0,
        )
        self._jobs.add(job)
        self._audit.append(
            AuditEvent(
                id=uuid.uuid4(),
                organization_id=principal.organization_id,
                actor_type=ActorType.USER.value,
                actor_id=principal.user_id,
                action=AuditAction.RECEIPT_UPLOADED.value,
                entity_type=EntityType.RECEIPT.value,
                entity_id=receipt.id,
                request_id=request_id,
                event_metadata={
                    "content_type": file_type.value,
                    "size_bytes": len(data),
                    "sha256": sha256,
                    "processing_job_id": str(job.id),
                    "idempotency_key_supplied": idempotency_key is not None,
                    "exact_duplicate_of": [str(other) for other in duplicate_of],
                },
            )
        )
        self._session.commit()
        return ReceiptUpload(
            receipt_id=receipt.id,
            processing_job_id=job.id,
            processing_status=JobStatus.PENDING,
            exact_duplicate_detected=bool(duplicate_of),
            replayed=False,
        )

    def _replay(self, existing: Receipt, sha256: str) -> ReceiptUpload:
        if existing.sha256 != sha256:
            raise IdempotencyKeyReused(
                "Idempotency-Key was already used for a different receipt file."
            )
        job = self._jobs.get_for_entity(
            existing.organization_id, JobType.RECEIPT_EXTRACTION, existing.id
        )
        if job is None:
            # Receipt and job are committed in one transaction, so this is a corrupted state.
            raise RuntimeError(f"Receipt {existing.id} has no extraction job.")
        return ReceiptUpload(
            receipt_id=existing.id,
            processing_job_id=job.id,
            processing_status=JobStatus(job.status),
            exact_duplicate_detected=bool(self._receipts.find_earlier_with_sha256(existing)),
            replayed=True,
        )

    def _discard_object(self, object_key: str) -> None:
        try:
            self._storage.delete(object_key)
        except (ObjectStorageError, OSError):
            # Don't mask the original failure. An orphaned object holds no DB reference and can
            # be swept later; log the key (no contents) so it can be found.
            logger.warning("Failed to discard orphaned receipt object", extra={"key": object_key})


@dataclass(frozen=True)
class ReceiptContent:
    content: bytes
    content_type: ReceiptFileType


class ReceiptQueryService:
    def __init__(self, session: Session, storage: ObjectStorage | None = None) -> None:
        self._storage = storage
        self._claims = ExpenseClaimRepository(session)
        self._receipts = ReceiptRepository(session)
        self._jobs = ProcessingJobRepository(session)
        self._extractions = ReceiptExtractionRepository(session)
        self._drafts = ExpenseDraftRepository(session)

    def get_receipt(self, principal: Principal, receipt_id: uuid.UUID) -> ReceiptView:
        receipt = self._authorized_receipt(principal, receipt_id)
        job = self._jobs.get_for_entity(
            receipt.organization_id, JobType.RECEIPT_EXTRACTION, receipt.id
        )
        if job is None:
            raise RuntimeError(f"Receipt {receipt.id} has no extraction job.")
        draft = self._drafts.get_for_receipt(receipt.organization_id, receipt.id)
        return ReceiptView(
            receipt_id=receipt.id,
            owner_user_id=receipt.owner_user_id,
            content_type=ReceiptFileType(receipt.content_type),
            size_bytes=receipt.size_bytes,
            sha256=receipt.sha256,
            upload_status=UploadStatus(receipt.upload_status),
            created_at=receipt.created_at,
            processing=_job_view(job),
            expense_draft_id=draft.id if draft else None,
        )

    def get_processing_job(self, principal: Principal, job_id: uuid.UUID) -> ProcessingJobView:
        job = self._jobs.get(principal.organization_id, job_id)
        if job is None:
            raise NotFound("Processing job not found.")
        # Access to a job follows access to the receipt it processes; NotFound either way.
        self._authorized_receipt(principal, job.entity_id, not_found="Processing job not found.")
        return _job_view(job)

    def get_extraction(self, principal: Principal, receipt_id: uuid.UUID) -> ExtractionView:
        receipt = self._authorized_receipt(principal, receipt_id)
        row = self._extractions.get_latest_for_receipt(receipt.organization_id, receipt.id)
        if row is None:
            job = self._jobs.get_for_entity(
                receipt.organization_id, JobType.RECEIPT_EXTRACTION, receipt.id
            )
            # Safe to distinguish from NotFound: the caller is already authorized for the receipt.
            raise ExtractionNotAvailable(
                "No extraction is available for this receipt yet.",
                details={"processing_status": job.status if job else None},
            )
        return ExtractionView(
            extraction_id=row.id,
            receipt_id=row.receipt_id,
            status=row.status,
            merchant=row.merchant,
            transaction_date=row.transaction_date,
            total=_money(row.total_amount, row.currency),
            tax=_money(row.tax_amount, row.tax_currency),
            tip=_money(row.tip_amount, row.tip_currency),
            receipt_number=row.receipt_number,
            payment_hint=row.payment_hint_redacted,
            line_items=row.line_items_json,
            confidence=row.confidence_json,
            issues=row.issues_json,
            provider=row.provider,
            model=row.model,
            prompt_version=row.prompt_version,
            validation_config_version=row.validation_config_version,
            created_at=row.created_at,
        )

    def get_content(self, principal: Principal, receipt_id: uuid.UUID) -> ReceiptContent:
        """The stored artifact, checked against its recorded hash before it is served."""
        receipt = self._authorized_receipt(principal, receipt_id)
        if self._storage is None:
            raise RuntimeError("ReceiptQueryService needs storage to serve content.")
        try:
            content = self._storage.get(receipt.object_key)
        except ObjectNotFound as exc:
            raise NotFound("Receipt file not found.") from exc
        except (ObjectStorageError, OSError) as exc:
            raise StorageUnavailable("Receipt storage is unavailable.") from exc
        if hashlib.sha256(content).hexdigest() != receipt.sha256:
            # Evidence must be exactly what was uploaded; never serve other bytes.
            logger.error("Receipt %s content does not match its hash", receipt.id)
            raise StorageUnavailable("Receipt file failed its integrity check.")
        return ReceiptContent(content, ReceiptFileType(receipt.content_type))

    def _authorized_receipt(
        self, principal: Principal, receipt_id: uuid.UUID, not_found: str = "Receipt not found."
    ) -> Receipt:
        receipt = self._receipts.get(principal.organization_id, receipt_id)
        # Same response for "missing" and "not yours" so IDs can't be probed (SECURITY.md §2).
        if receipt is None:
            raise NotFound(not_found)
        if not can_view_receipt(principal, receipt.owner_user_id) and not can_view_receipt(
            principal,
            receipt.owner_user_id,
            assigned_approver=self._claims.approver_assigned_to_receipt(
                receipt.organization_id, receipt.id, principal.user_id
            ),
        ):
            raise NotFound(not_found)
        return receipt


def _money(amount: Decimal | None, currency: str | None) -> dict[str, str] | None:
    if amount is None or currency is None:
        return None
    # The column preserves the extracted scale, so this round-trips the receipt's own digits.
    return {"amount": str(amount), "currency": currency}


def _job_view(job: ProcessingJob) -> ProcessingJobView:
    return ProcessingJobView(
        job_id=job.id,
        job_type=JobType(job.job_type),
        status=JobStatus(job.status),
        attempt_count=job.attempt_count,
        last_error_code=job.last_error_code,
    )
