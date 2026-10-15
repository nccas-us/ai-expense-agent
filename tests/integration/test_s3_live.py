"""Opt-in check of S3ObjectStorage against a real S3-compatible server (ADR-022). Skipped
unless S3_LIVE=1. Defaults to the local server from docker-compose.yml; point S3_ENDPOINT_URL,
S3_BUCKET and the AWS_* variables at Amazon S3 to check a real bucket (it must exist there).

    docker compose --profile s3 up -d
    S3_LIVE=1 pytest -m s3_live
"""

import os
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from app.ai.extractor import ReceiptExtractor
from app.config import Settings
from app.domain.receipts.extraction import DEFAULT_EXTRACTION_VALIDATION
from app.integrations.storage.base import ObjectAlreadyExists, ObjectNotFound
from app.integrations.storage.s3 import S3ObjectStorage
from app.main import create_app
from app.persistence.db import create_session_factory
from app.services.extraction import ExtractionJobPolicy, JobOutcome, ReceiptExtractionJobRunner
from tests.conftest import DEV_AUTH_TOKENS, EMPLOYEE_A
from tests.fixtures import receipt_files
from tests.fixtures.ai import ScriptedProvider, valid_output

pytestmark = [
    pytest.mark.s3_live,
    pytest.mark.skipif(os.environ.get("S3_LIVE") != "1", reason="set S3_LIVE=1 to run"),
]

LOCAL_ENDPOINT = "http://localhost:58333"
ENDPOINT = os.environ.get("S3_ENDPOINT_URL", LOCAL_ENDPOINT) or None
BUCKET = os.environ.get("S3_BUCKET", "receipts-live-test")
REGION = os.environ.get("S3_REGION", "us-east-1")
# The local server doesn't implement server-side encryption.
ENCRYPTION = None if ENDPOINT == LOCAL_ENDPOINT else "AES256"


@pytest.fixture
def prefix(monkeypatch: pytest.MonkeyPatch) -> str:
    if ENDPOINT == LOCAL_ENDPOINT:
        # The local server accepts any key pair.
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "local")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "local")
        bucket = S3ObjectStorage.connect(BUCKET, region=REGION, endpoint_url=ENDPOINT)
        if not bucket.check():
            bucket._client.create_bucket(Bucket=BUCKET)
    return f"live-test/{uuid.uuid4().hex}/"


@pytest.fixture
def storage(prefix: str) -> Iterator[S3ObjectStorage]:
    yield S3ObjectStorage.connect(
        BUCKET,
        prefix=prefix,
        region=REGION,
        endpoint_url=ENDPOINT,
        server_side_encryption=ENCRYPTION,
    )


def test_write_once_round_trip_and_delete(storage: S3ObjectStorage) -> None:
    key = f"organizations/{uuid.uuid4()}/receipts/{uuid.uuid4()}"
    assert storage.check() is True

    storage.put(key, b"live receipt bytes", "image/png")
    with pytest.raises(ObjectAlreadyExists):
        storage.put(key, b"replacement", "image/png")
    assert storage.get(key) == b"live receipt bytes"

    storage.delete(key)
    storage.delete(key)
    with pytest.raises(ObjectNotFound):
        storage.get(key)


@pytest.mark.postgres
def test_upload_extract_and_read_back_through_s3(
    prefix: str, migrated_postgres_url: str, db_engine: Engine
) -> None:
    """The API and the worker with STORAGE_BACKEND=s3: the receipt goes to the bucket, the
    worker reads it from there, and the content endpoint returns the original bytes."""
    settings = Settings(
        app_env="test",
        database_url=migrated_postgres_url,
        dev_auth_tokens=DEV_AUTH_TOKENS,
        export_adapter="none",
        storage_backend="s3",
        s3_bucket=BUCKET,
        s3_prefix=prefix,
        s3_region=REGION,
        s3_endpoint_url=ENDPOINT,
        s3_server_side_encryption=ENCRYPTION,
    )
    content = receipt_files.pdf(uuid.uuid4().hex)
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/v1/ready").json()["checks"]["storage"] == "ok"
        response = client.post(
            "/api/v1/receipts",
            files={"file": ("r.pdf", content, "application/pdf")},
            headers=EMPLOYEE_A.headers,
        )
        assert response.status_code == 202, response.text
        receipt_id = response.json()["receipt_id"]

        runner = ReceiptExtractionJobRunner(
            session_factory=create_session_factory(db_engine),
            storage=client.app.state.storage,  # type: ignore[attr-defined]
            extractor=ReceiptExtractor(ScriptedProvider([valid_output()])),
            policy=ExtractionJobPolicy(3, 30, 600, DEFAULT_EXTRACTION_VALIDATION),
        )
        result = runner.run_next()
        assert result is not None and result.outcome is JobOutcome.SUCCEEDED

        stored = client.get(f"/api/v1/receipts/{receipt_id}/content", headers=EMPLOYEE_A.headers)
        assert stored.status_code == 200
        assert stored.content == content
        receipt = client.get(f"/api/v1/receipts/{receipt_id}", headers=EMPLOYEE_A.headers).json()
        assert receipt["expense_draft_id"]
