import io

import pytest

from app.domain.errors import ReceiptTooLarge
from app.services.receipts import read_bounded


class _CountingStream(io.BytesIO):
    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.bytes_read = 0

    def read(self, size: int | None = -1) -> bytes:
        chunk = super().read(size)
        self.bytes_read += len(chunk)
        return chunk


@pytest.mark.parametrize("size", [0, 1, 1000, 1024])
def test_returns_data_at_or_under_limit(size: int) -> None:
    assert read_bounded(io.BytesIO(b"x" * size), max_bytes=1024) == b"x" * size


def test_rejects_one_byte_over_limit() -> None:
    with pytest.raises(ReceiptTooLarge) as excinfo:
        read_bounded(io.BytesIO(b"x" * 1025), max_bytes=1024)
    assert excinfo.value.details == {"max_bytes": 1024}


def test_stops_reading_soon_after_limit() -> None:
    stream = _CountingStream(b"x" * (10 * 1024 * 1024))
    with pytest.raises(ReceiptTooLarge):
        read_bounded(stream, max_bytes=1024)
    # One chunk past the limit at most, not the whole 10 MiB.
    assert stream.bytes_read <= 1024 + 64 * 1024
