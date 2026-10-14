import uuid
from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Header, Request, Response, UploadFile, status
from pydantic import BaseModel

from app.api.dependencies import (
    get_principal,
    get_receipt_intake_service,
    get_receipt_query_service,
)
from app.domain.processing.jobs import JobStatus, JobType
from app.domain.receipts.extraction import ExtractionStatus
from app.domain.receipts.file_types import ReceiptFileType
from app.domain.receipts.statuses import UploadStatus
from app.security.principal import Principal
from app.services.receipts import (
    ProcessingJobView,
    ReceiptIntakeService,
    ReceiptQueryService,
)

router = APIRouter(tags=["receipts"])

# Same charset as X-Request-ID: keys are stored and may appear in audit/log tooling.
IDEMPOTENCY_KEY_PATTERN = r"^[A-Za-z0-9._:-]{1,128}$"


class ReceiptUploadResponse(BaseModel):
    receipt_id: uuid.UUID
    processing_job_id: uuid.UUID
    status: JobStatus
    exact_duplicate_detected: bool


class ProcessingJobResponse(BaseModel):
    job_id: uuid.UUID
    job_type: JobType
    status: JobStatus
    attempt_count: int
    last_error_code: str | None

    @classmethod
    def from_view(cls, view: ProcessingJobView) -> "ProcessingJobResponse":
        return cls(
            job_id=view.job_id,
            job_type=view.job_type,
            status=view.status,
            attempt_count=view.attempt_count,
            last_error_code=view.last_error_code,
        )


class MoneyResponse(BaseModel):
    amount: str
    currency: str


class ExtractionIssueResponse(BaseModel):
    code: str
    field: str | None
    details: dict[str, Any]


class ExtractionResponse(BaseModel):
    extraction_id: uuid.UUID
    receipt_id: uuid.UUID
    status: ExtractionStatus
    merchant: str | None
    transaction_date: date | None
    total: MoneyResponse | None
    tax: MoneyResponse | None
    tip: MoneyResponse | None
    receipt_number: str | None
    payment_hint: str | None
    line_items: list[dict[str, Any]]
    confidence: dict[str, float]
    issues: list[ExtractionIssueResponse]
    provider: str
    model: str
    prompt_version: str
    validation_config_version: str
    created_at: datetime


class ReceiptResponse(BaseModel):
    receipt_id: uuid.UUID
    owner_user_id: uuid.UUID
    content_type: ReceiptFileType
    size_bytes: int
    sha256: str
    upload_status: UploadStatus
    created_at: datetime
    processing: ProcessingJobResponse
    expense_draft_id: uuid.UUID | None


@router.post(
    "/receipts",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Upload a receipt (JPEG, PNG, or PDF)",
)
def upload_receipt(
    request: Request,
    file: Annotated[UploadFile, File(description="Receipt image or PDF.")],
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ReceiptIntakeService, Depends(get_receipt_intake_service)],
    idempotency_key: Annotated[
        str | None,
        Header(
            alias="Idempotency-Key",
            pattern=IDEMPOTENCY_KEY_PATTERN,
            description="Retries with the same key and file return the original result.",
        ),
    ] = None,
) -> ReceiptUploadResponse:
    result = service.upload(
        principal,
        file.file,
        declared_content_type=file.content_type,
        filename=file.filename,
        idempotency_key=idempotency_key,
        request_id=getattr(request.state, "request_id", None),
    )
    return ReceiptUploadResponse(
        receipt_id=result.receipt_id,
        processing_job_id=result.processing_job_id,
        status=result.processing_status,
        exact_duplicate_detected=result.exact_duplicate_detected,
    )


@router.get("/receipts/{receipt_id}")
def get_receipt(
    receipt_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ReceiptQueryService, Depends(get_receipt_query_service)],
) -> ReceiptResponse:
    view = service.get_receipt(principal, receipt_id)
    return ReceiptResponse(
        receipt_id=view.receipt_id,
        owner_user_id=view.owner_user_id,
        content_type=view.content_type,
        size_bytes=view.size_bytes,
        sha256=view.sha256,
        upload_status=view.upload_status,
        created_at=view.created_at,
        processing=ProcessingJobResponse.from_view(view.processing),
        expense_draft_id=view.expense_draft_id,
    )


_EXTENSION = {
    ReceiptFileType.JPEG: "jpg",
    ReceiptFileType.PNG: "png",
    ReceiptFileType.PDF: "pdf",
}


@router.get(
    "/receipts/{receipt_id}/content",
    summary="The receipt file itself",
    response_class=Response,
    responses={200: {"content": {"image/jpeg": {}, "image/png": {}, "application/pdf": {}}}},
)
def get_receipt_content(
    receipt_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ReceiptQueryService, Depends(get_receipt_query_service)],
) -> Response:
    content = service.get_content(principal, receipt_id)
    return Response(
        content=content.content,
        media_type=content.content_type.value,
        headers={
            "Content-Disposition": (
                f'inline; filename="receipt-{receipt_id}.{_EXTENSION[content.content_type]}"'
            ),
            # Uploaded bytes: never sniffed as something else, never cached by shared caches,
            # and sandboxed so an embedded document can't run script against this origin.
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
            "Content-Security-Policy": "sandbox; default-src 'none'; img-src 'self'",
        },
    )


@router.get("/receipts/{receipt_id}/extraction")
def get_receipt_extraction(
    receipt_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ReceiptQueryService, Depends(get_receipt_query_service)],
) -> ExtractionResponse:
    view = service.get_extraction(principal, receipt_id)
    return ExtractionResponse(
        extraction_id=view.extraction_id,
        receipt_id=view.receipt_id,
        status=ExtractionStatus(view.status),
        merchant=view.merchant,
        transaction_date=view.transaction_date,
        total=MoneyResponse(**view.total) if view.total else None,
        tax=MoneyResponse(**view.tax) if view.tax else None,
        tip=MoneyResponse(**view.tip) if view.tip else None,
        receipt_number=view.receipt_number,
        payment_hint=view.payment_hint,
        line_items=view.line_items,
        confidence=view.confidence,
        issues=[ExtractionIssueResponse(**issue) for issue in view.issues],
        provider=view.provider,
        model=view.model,
        prompt_version=view.prompt_version,
        validation_config_version=view.validation_config_version,
        created_at=view.created_at,
    )


@router.get("/processing-jobs/{job_id}")
def get_processing_job(
    job_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    service: Annotated[ReceiptQueryService, Depends(get_receipt_query_service)],
) -> ProcessingJobResponse:
    return ProcessingJobResponse.from_view(service.get_processing_job(principal, job_id))
