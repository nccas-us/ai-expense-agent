import pytest

from app.domain.errors import UnsupportedReceiptType
from app.domain.receipts.file_types import (
    SIGNATURE_BYTES,
    ReceiptFileType,
    detect_file_type,
    validate_receipt_file,
)
from tests.fixtures import receipt_files


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (receipt_files.jpeg(), ReceiptFileType.JPEG),
        (receipt_files.png(), ReceiptFileType.PNG),
        (receipt_files.pdf(), ReceiptFileType.PDF),
    ],
)
def test_detects_supported_types_from_magic_bytes(data: bytes, expected: ReceiptFileType) -> None:
    assert detect_file_type(data[:SIGNATURE_BYTES]) == expected


@pytest.mark.parametrize(
    "data",
    [
        b"GIF89a....",
        b"<html><script>alert(1)</script>",
        b"MZ\x90\x00 windows executable",
        b"PK\x03\x04 zip archive",
        b"\xff\xd8",  # truncated JPEG signature
        b"x%PDF-1.4",  # PDF marker not at offset 0
    ],
)
def test_rejects_unsupported_or_disguised_content(data: bytes) -> None:
    with pytest.raises(UnsupportedReceiptType):
        validate_receipt_file(data[:SIGNATURE_BYTES], None, None)


@pytest.mark.parametrize(
    "declared", [None, "", "application/octet-stream", "application/pdf; charset=binary"]
)
def test_accepts_generic_or_matching_declared_type(declared: str | None) -> None:
    head = receipt_files.pdf()[:SIGNATURE_BYTES]
    assert validate_receipt_file(head, declared, "receipt.pdf") == ReceiptFileType.PDF


@pytest.mark.parametrize("declared", ["image/jpg", "image/pjpeg", "IMAGE/JPEG"])
def test_accepts_jpeg_content_type_aliases(declared: str) -> None:
    head = receipt_files.jpeg()[:SIGNATURE_BYTES]
    assert validate_receipt_file(head, declared, "r.JPG") == ReceiptFileType.JPEG


def test_rejects_declared_type_that_contradicts_contents() -> None:
    head = receipt_files.png()[:SIGNATURE_BYTES]
    with pytest.raises(UnsupportedReceiptType) as excinfo:
        validate_receipt_file(head, "application/pdf", None)
    assert excinfo.value.details == {"declared": "application/pdf", "detected": "image/png"}


@pytest.mark.parametrize("filename", ["receipt.exe", "receipt.pdf.exe", "receipt.png"])
def test_rejects_extension_that_contradicts_contents(filename: str) -> None:
    head = receipt_files.pdf()[:SIGNATURE_BYTES]
    with pytest.raises(UnsupportedReceiptType):
        validate_receipt_file(head, None, filename)


@pytest.mark.parametrize("filename", [None, "", "receipt"])
def test_missing_extension_is_allowed(filename: str | None) -> None:
    head = receipt_files.png()[:SIGNATURE_BYTES]
    assert validate_receipt_file(head, None, filename) == ReceiptFileType.PNG
