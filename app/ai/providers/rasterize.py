"""Render a single-page PDF receipt to PNG for image-only vision models (ADR-011).

Rendering is bounded: the output never exceeds MAX_WIDTH x MAX_HEIGHT pixels whatever page
size the PDF declares, so a hostile PDF can't make the worker allocate a huge bitmap.
Multi-page PDFs are rejected rather than silently truncated to page one.
"""

import io

import pypdfium2 as pdfium

from app.domain.errors import ReceiptNotProcessable

# Local vision models downscale large images (Llama 3.2 Vision: at most 2x2 tiles of 560 px),
# so more pixels add memory, not legibility.
MAX_WIDTH = 1120
MAX_HEIGHT = 2240
# Upscaling small pages past ~216 DPI adds pixels, not detail.
_MAX_SCALE = 3.0


def pdf_to_png(content: bytes) -> bytes:
    try:
        document = pdfium.PdfDocument(content)
    except pdfium.PdfiumError as exc:
        raise ReceiptNotProcessable("Receipt PDF could not be read.") from exc
    try:
        pages = len(document)
        if pages != 1:
            raise ReceiptNotProcessable(
                "Only single-page PDFs can be extracted with this provider.",
                details={"pages": pages, "max_pages": 1},
            )
        page = document[0]
        try:
            width, height = page.get_size()
            if width <= 0 or height <= 0:
                raise ReceiptNotProcessable("Receipt PDF page has no area.")
            scale = min(MAX_WIDTH / width, MAX_HEIGHT / height, _MAX_SCALE)
            bitmap = page.render(scale=scale)
            try:
                image = bitmap.to_pil()
                buffer = io.BytesIO()
                image.save(buffer, format="PNG", optimize=True)
                return buffer.getvalue()
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        document.close()
