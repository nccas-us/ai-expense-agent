"""S3ObjectStorage against moto's in-process S3 (no network, no AWS account)."""

from collections.abc import Iterator
from typing import TYPE_CHECKING

import boto3
import pytest
from moto import mock_aws

from app.integrations.storage.base import (
    InvalidObjectKey,
    ObjectAlreadyExists,
    ObjectNotFound,
    ObjectStorageError,
)
from app.integrations.storage.s3 import S3ObjectStorage

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

BUCKET = "receipts-test"
KEY = "organizations/org-1/receipts/abc"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator["S3Client"]:
    # Dummy credentials: boto3 needs some to sign requests, and moto accepts any.
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        yield s3


@pytest.fixture
def storage(client: "S3Client") -> S3ObjectStorage:
    return S3ObjectStorage(client, BUCKET, prefix="receipts/", server_side_encryption="AES256")


def test_put_then_get_round_trips_under_the_prefix(
    storage: S3ObjectStorage, client: "S3Client"
) -> None:
    storage.put(KEY, b"receipt-bytes", "application/pdf")

    assert storage.get(KEY) == b"receipt-bytes"
    head = client.head_object(Bucket=BUCKET, Key=f"receipts/{KEY}")
    assert head["ContentType"] == "application/pdf"
    assert head["ServerSideEncryption"] == "AES256"


def test_put_never_overwrites_existing_object(storage: S3ObjectStorage) -> None:
    storage.put(KEY, b"original", "application/pdf")

    with pytest.raises(ObjectAlreadyExists):
        storage.put(KEY, b"replacement", "application/pdf")
    assert storage.get(KEY) == b"original"


def test_get_missing_object_raises_not_found(storage: S3ObjectStorage) -> None:
    with pytest.raises(ObjectNotFound):
        storage.get(KEY)


def test_delete_is_idempotent(storage: S3ObjectStorage) -> None:
    storage.put(KEY, b"x", "application/pdf")
    storage.delete(KEY)
    storage.delete(KEY)

    with pytest.raises(ObjectNotFound):
        storage.get(KEY)


@pytest.mark.parametrize("key", ["../etc/passwd", "a/../b", "/abs", "", "a//b", "a b"])
def test_rejects_unsafe_keys(storage: S3ObjectStorage, key: str) -> None:
    with pytest.raises(InvalidObjectKey):
        storage.put(key, b"x", "application/pdf")
    with pytest.raises(InvalidObjectKey):
        storage.get(key)


def test_missing_bucket_is_a_storage_error_and_not_ready(client: "S3Client") -> None:
    storage = S3ObjectStorage(client, "no-such-bucket")

    with pytest.raises(ObjectStorageError) as raised:
        storage.put(KEY, b"x", "application/pdf")
    assert "no-such-bucket" not in str(raised.value)
    assert storage.check() is False


def test_check_is_true_for_a_reachable_bucket(storage: S3ObjectStorage) -> None:
    assert storage.check() is True


def test_unreachable_endpoint_is_a_storage_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    storage = S3ObjectStorage.connect(
        BUCKET, region="us-east-1", endpoint_url="http://127.0.0.1:9", timeout_seconds=1
    )

    with pytest.raises(ObjectStorageError):
        storage.get(KEY)
    assert storage.check() is False
    # The failure is reported by exception type only, never with the endpoint or key.
    message = _error_of(storage)
    assert message.endswith("Error")
    assert "127.0.0.1" not in message
    assert KEY not in message


def _error_of(storage: S3ObjectStorage) -> str:
    try:
        storage.put(KEY, b"x", "application/pdf")
    except ObjectStorageError as exc:
        return str(exc)
    raise AssertionError("expected a storage error")
