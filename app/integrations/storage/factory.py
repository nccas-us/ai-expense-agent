from app.config import Settings
from app.integrations.storage.base import ObjectStorage
from app.integrations.storage.local import LocalFileStorage
from app.integrations.storage.s3 import S3ObjectStorage


def build_storage(settings: Settings) -> ObjectStorage:
    """The receipt store for the API and the worker (ADR-022)."""
    if settings.storage_backend == "s3":
        assert settings.s3_bucket  # noqa: S101  (guaranteed by Settings validation)
        return S3ObjectStorage.connect(
            settings.s3_bucket,
            prefix=settings.s3_prefix,
            region=settings.s3_region,
            endpoint_url=settings.s3_endpoint_url,
            server_side_encryption=settings.s3_server_side_encryption,
            kms_key_id=settings.s3_kms_key_id,
            timeout_seconds=settings.s3_timeout_seconds,
        )
    return LocalFileStorage(settings.storage_local_root)
