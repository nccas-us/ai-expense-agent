"""S3-compatible object storage for production (ADR-022). Works with Amazon S3 and with
S3-compatible servers such as MinIO (S3_ENDPOINT_URL).

Credentials come from boto3's default chain (the EC2 instance role in production, AWS_* variables
for MinIO in development), never from Settings, so they can't end up in a settings dump."""

from typing import TYPE_CHECKING, Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.integrations.storage.base import (
    InvalidObjectKey,
    ObjectAlreadyExists,
    ObjectNotFound,
    ObjectStorageError,
)
from app.integrations.storage.local import is_safe_key

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

_NOT_FOUND = frozenset({"NoSuchKey", "404", "NotFound"})


class S3ObjectStorage:
    def __init__(
        self,
        client: "S3Client",
        bucket: str,
        prefix: str = "",
        server_side_encryption: str | None = None,
        kms_key_id: str | None = None,
    ) -> None:
        self._client = client
        self._bucket = bucket
        self._prefix = prefix
        self._encryption: dict[str, Any] = {}
        if server_side_encryption:
            self._encryption["ServerSideEncryption"] = server_side_encryption
        if kms_key_id:
            self._encryption["SSEKMSKeyId"] = kms_key_id

    @classmethod
    def connect(
        cls,
        bucket: str,
        *,
        prefix: str = "",
        region: str | None = None,
        endpoint_url: str | None = None,
        server_side_encryption: str | None = None,
        kms_key_id: str | None = None,
        timeout_seconds: float = 10,
    ) -> "S3ObjectStorage":
        config = Config(
            connect_timeout=timeout_seconds,
            read_timeout=timeout_seconds,
            retries={"mode": "standard", "max_attempts": 3},
            # MinIO and other S3-compatible servers usually don't do virtual-hosted buckets.
            s3={"addressing_style": "path" if endpoint_url else "auto"},
        )
        client = boto3.client("s3", region_name=region, endpoint_url=endpoint_url, config=config)
        return cls(client, bucket, prefix, server_side_encryption, kms_key_id)

    def put(self, key: str, data: bytes, content_type: str) -> None:
        try:
            # If-None-Match: * makes S3 refuse to replace an existing object, so write-once
            # holds without a check-then-write race (receipts are evidence).
            self._client.put_object(
                Bucket=self._bucket,
                Key=self._object_name(key),
                Body=data,
                ContentType=content_type,
                IfNoneMatch="*",
                **self._encryption,
            )
        except ClientError as exc:
            if _status(exc) == 412:
                raise ObjectAlreadyExists(key) from exc
            raise ObjectStorageError(_describe(exc)) from exc
        except BotoCoreError as exc:
            raise ObjectStorageError(type(exc).__name__) from exc

    def get(self, key: str) -> bytes:
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=self._object_name(key))
            return response["Body"].read()
        except ClientError as exc:
            if _code(exc) in _NOT_FOUND:
                raise ObjectNotFound(key) from exc
            raise ObjectStorageError(_describe(exc)) from exc
        except BotoCoreError as exc:
            raise ObjectStorageError(type(exc).__name__) from exc

    def delete(self, key: str) -> None:
        try:
            # S3 deletes are idempotent: a missing key is not an error.
            self._client.delete_object(Bucket=self._bucket, Key=self._object_name(key))
        except ClientError as exc:
            raise ObjectStorageError(_describe(exc)) from exc
        except BotoCoreError as exc:
            raise ObjectStorageError(type(exc).__name__) from exc

    def check(self) -> bool:
        """Readiness: the bucket exists and these credentials can reach it."""
        try:
            self._client.head_bucket(Bucket=self._bucket)
        except (ClientError, BotoCoreError):
            return False
        return True

    def _object_name(self, key: str) -> str:
        if not is_safe_key(key):
            raise InvalidObjectKey(key)
        return f"{self._prefix}{key}"


def _code(exc: ClientError) -> str:
    return str(exc.response.get("Error", {}).get("Code", ""))


def _status(exc: ClientError) -> int:
    return int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))


def _describe(exc: ClientError) -> str:
    # Error code and status only: messages can echo the bucket and key.
    return f"S3 error {_code(exc) or 'unknown'} (HTTP {_status(exc)})"
