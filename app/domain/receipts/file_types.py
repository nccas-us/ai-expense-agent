"""Receipt file-type validation. Magic bytes are authoritative; the client's declared content
type and filename extension are only cross-checked against them (docs/DESIGN.md §2 Step 1).

HEIC is accepted only after client-side conversion (FR-001), so it is not a stored type."""

from enum import StrEnum
from pathlib import PurePath

from app.domain.errors import UnsupportedReceiptType


class ReceiptFileType(StrEnum):
    JPEG = "image/jpeg"
    PNG = "image/png"
    PDF = "application/pdf"


_SIGNATURES: tuple[tuple[bytes, ReceiptFileType], ...] = (
    (b"\xff\xd8\xff", ReceiptFileType.JPEG),
    (b"\x89PNG\r\n\x1a\n", ReceiptFileType.PNG),
    (b"%PDF-", ReceiptFileType.PDF),
)

# Bytes needed to recognise every signature above.
SIGNATURE_BYTES = max(len(signature) for signature, _ in _SIGNATURES)

_EXTENSIONS: dict[ReceiptFileType, frozenset[str]] = {
    ReceiptFileType.JPEG: frozenset({".jpg", ".jpeg"}),
    ReceiptFileType.PNG: frozenset({".png"}),
    ReceiptFileType.PDF: frozenset({".pdf"}),
}

_CONTENT_TYPE_ALIASES = {"image/jpg": ReceiptFileType.JPEG, "image/pjpeg": ReceiptFileType.JPEG}

# Generic types that carry no claim about the format; clients and tools send these when they
# don't know better, so they are not treated as a mismatch.
_GENERIC_CONTENT_TYPES = frozenset({"", "application/octet-stream"})


def detect_file_type(head: bytes) -> ReceiptFileType | None:
    for signature, file_type in _SIGNATURES:
        if head.startswith(signature):
            return file_type
    return None


def validate_receipt_file(
    head: bytes, declared_content_type: str | None, filename: str | None
) -> ReceiptFileType:
    detected = detect_file_type(head)
    if detected is None:
        raise UnsupportedReceiptType(
            "Receipt must be a JPEG, PNG, or PDF file.",
            details={"supported_types": [t.value for t in ReceiptFileType]},
        )

    declared = (declared_content_type or "").split(";", 1)[0].strip().lower()
    if declared not in _GENERIC_CONTENT_TYPES:
        declared_type = _CONTENT_TYPE_ALIASES.get(declared, declared)
        if declared_type != detected:
            raise UnsupportedReceiptType(
                "Declared content type does not match the file contents.",
                details={"declared": declared, "detected": detected.value},
            )

    suffix = PurePath(filename).suffix.lower() if filename else ""
    if suffix and suffix not in _EXTENSIONS[detected]:
        raise UnsupportedReceiptType(
            "File extension does not match the file contents.",
            details={"extension": suffix, "detected": detected.value},
        )
    return detected
