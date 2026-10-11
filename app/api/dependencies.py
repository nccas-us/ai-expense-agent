"""FastAPI dependencies. Resources live on `app.state` (set up in `create_app`) rather than
module globals, so tests can build isolated apps with their own settings."""

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.config import Settings
from app.domain.errors import AuthenticationRequired
from app.integrations.storage.base import ObjectStorage
from app.security.authentication import Authenticator
from app.security.principal import Principal
from app.services.receipts import ReceiptIntakeService, ReceiptQueryService


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_engine(request: Request) -> Engine:
    engine: Engine = request.app.state.engine
    return engine


def get_db_session(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        yield session


def get_storage(request: Request) -> ObjectStorage:
    storage: ObjectStorage = request.app.state.storage
    return storage


def get_authenticator(request: Request) -> Authenticator:
    authenticator: Authenticator = request.app.state.authenticator
    return authenticator


def get_principal(
    request: Request, authenticator: Annotated[Authenticator, Depends(get_authenticator)]
) -> Principal:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    principal = (
        authenticator.authenticate(token.strip())
        if scheme.lower() == "bearer" and token.strip()
        else None
    )
    if principal is None:
        # One message for missing, malformed and unknown tokens: don't help token guessing.
        raise AuthenticationRequired("Valid bearer token required.")
    return principal


def get_receipt_intake_service(
    session: Annotated[Session, Depends(get_db_session)],
    storage: Annotated[ObjectStorage, Depends(get_storage)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ReceiptIntakeService:
    return ReceiptIntakeService(session, storage, settings.max_upload_bytes)


def get_receipt_query_service(
    session: Annotated[Session, Depends(get_db_session)],
) -> ReceiptQueryService:
    return ReceiptQueryService(session)
