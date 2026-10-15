"""Filesystem object storage for local development and tests. Production uses the S3 adapter
(`s3.py`, ADR-022) behind the same ObjectStorage protocol."""

import os
import re
from pathlib import Path

from app.integrations.storage.base import InvalidObjectKey, ObjectAlreadyExists, ObjectNotFound

# Keys are generated server-side, but validate anyway so a bug can never turn a key into a path
# outside the storage root.
_SAFE_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*(/[A-Za-z0-9][A-Za-z0-9_.-]*)*$")


def is_safe_key(key: str) -> bool:
    return bool(_SAFE_KEY.match(key)) and ".." not in key.split("/")


class LocalFileStorage:
    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    def put(self, key: str, data: bytes, content_type: str) -> None:
        path = self._path_for(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            # "x" mode fails if the file exists: enforces write-once without a check/write race.
            with path.open("xb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        except FileExistsError as exc:
            raise ObjectAlreadyExists(key) from exc

    def get(self, key: str) -> bytes:
        try:
            return self._path_for(key).read_bytes()
        except FileNotFoundError as exc:
            raise ObjectNotFound(key) from exc

    def delete(self, key: str) -> None:
        self._path_for(key).unlink(missing_ok=True)

    def check(self) -> bool:
        """Readiness: the root exists (or can be created) and is writable."""
        try:
            self._root.mkdir(parents=True, exist_ok=True)
        except OSError:
            return False
        return os.access(self._root, os.W_OK)

    def _path_for(self, key: str) -> Path:
        if not is_safe_key(key):
            raise InvalidObjectKey(key)
        path = (self._root / key).resolve()
        if not path.is_relative_to(self._root):
            raise InvalidObjectKey(key)
        return path
