from pathlib import Path

import pytest

from app.integrations.storage.base import InvalidObjectKey, ObjectAlreadyExists, ObjectNotFound
from app.integrations.storage.local import LocalFileStorage

KEY = "organizations/org-1/receipts/abc"


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path)


def test_put_then_get_round_trips(storage: LocalFileStorage) -> None:
    storage.put(KEY, b"receipt-bytes", "application/pdf")
    assert storage.get(KEY) == b"receipt-bytes"


def test_put_never_overwrites_existing_object(storage: LocalFileStorage) -> None:
    storage.put(KEY, b"original", "application/pdf")
    with pytest.raises(ObjectAlreadyExists):
        storage.put(KEY, b"replacement", "application/pdf")
    assert storage.get(KEY) == b"original"


def test_get_missing_object_raises(storage: LocalFileStorage) -> None:
    with pytest.raises(ObjectNotFound):
        storage.get(KEY)


def test_delete_is_idempotent(storage: LocalFileStorage) -> None:
    storage.put(KEY, b"x", "application/pdf")
    storage.delete(KEY)
    storage.delete(KEY)
    with pytest.raises(ObjectNotFound):
        storage.get(KEY)


@pytest.mark.parametrize(
    "key",
    [
        "../outside",
        "organizations/../../outside",
        "/absolute/path",
        "C:/windows/system32",
        "organizations\\..\\outside",
        "",
        "trailing/",
        "double//slash",
        ".hidden",
    ],
)
def test_rejects_keys_that_could_escape_root(
    storage: LocalFileStorage, tmp_path: Path, key: str
) -> None:
    with pytest.raises(InvalidObjectKey):
        storage.put(key, b"x", "application/pdf")
    assert not (tmp_path.parent / "outside").exists()
