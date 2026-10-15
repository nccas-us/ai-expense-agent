from typing import Protocol


class ObjectStorageError(Exception):
    """Base for storage adapter failures; services translate these into domain errors."""


class ObjectAlreadyExists(ObjectStorageError):
    pass


class ObjectNotFound(ObjectStorageError):
    pass


class InvalidObjectKey(ObjectStorageError):
    pass


class ObjectStorage(Protocol):
    """Write-once object store. Receipt artifacts are immutable evidence, so `put` must never
    overwrite an existing key."""

    def put(self, key: str, data: bytes, content_type: str) -> None: ...

    def get(self, key: str) -> bytes: ...

    def delete(self, key: str) -> None:
        """Remove an object if present. Used only to clean up artifacts whose database record
        was never committed; missing keys are not an error."""
        ...

    def check(self) -> bool:
        """Readiness probe: True when the store is reachable and writable. Never raises."""
        ...
