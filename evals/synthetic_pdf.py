"""Renders synthetic receipts as single-page PDFs: text only, no dependencies, deterministic.

Evaluation receipts are generated from text in `receipts_v1.json` rather than committed as
binaries, so the dataset is reviewable and can never contain a real receipt.
"""

_PAGE_WIDTH = 300
_MARGIN = 20
_FONT_SIZE = 10
_LEADING = 13


def _pdf_string(line: str) -> bytes:
    """A PDF literal string in WinAnsi (cp1252) encoding, so symbols like EUR/GBP/JPY signs
    render with the standard Helvetica font."""
    out = bytearray(b"(")
    for byte in line.encode("cp1252"):
        if byte in b"()\\":
            out += b"\\" + bytes([byte])
        elif byte < 32 or byte > 126:
            out += f"\\{byte:03o}".encode()
        else:
            out.append(byte)
    out += b")"
    return bytes(out)


def render_receipt_pdf(lines: list[str]) -> bytes:
    height = 2 * _MARGIN + _LEADING * max(len(lines), 1)
    top = height - _MARGIN - _FONT_SIZE
    text = [f"BT /F1 {_FONT_SIZE} Tf {_LEADING} TL {_MARGIN} {top} Td".encode()]
    for index, line in enumerate(lines):
        text.append((b"" if index == 0 else b"T* ") + _pdf_string(line) + b" Tj")
    text.append(b"ET")
    content = b"\n".join(text)

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_PAGE_WIDTH} {height}] "
        "/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream",
    ]

    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_at = len(pdf)
    pdf += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        pdf += f"{offset:010d} 00000 n \n".encode()
    pdf += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n"
    ).encode()
    return bytes(pdf)
