"""Synthetic receipt files: valid magic bytes plus filler. No real receipts or PII.

Pass `variant` to get distinct content (and so a distinct SHA-256) of the same type."""


def jpeg(variant: str = "") -> bytes:
    return b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"synthetic-jpeg" + variant.encode()


def png(variant: str = "") -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"synthetic-png" + variant.encode()


def pdf(variant: str = "") -> bytes:
    return b"%PDF-1.4\n% synthetic receipt\n" + variant.encode()
