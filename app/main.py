import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.errors import install_error_handlers
from app.api.middleware import csrf_middleware, request_id_middleware
from app.api.routes import (
    approvals,
    auth,
    expense_assessments,
    expense_categories,
    expense_claims,
    expense_drafts,
    health,
    me,
    policy_sets,
    receipts,
    users,
)
from app.config import Settings
from app.integrations.storage.local import LocalFileStorage
from app.persistence.db import create_db_engine, create_session_factory
from app.security.authentication import DevTokenAuthenticator
from app.security.oidc import build_providers

API_PREFIX = "/api/v1"


def create_app(settings: Settings | None = None) -> FastAPI:
    """Application factory. Run with `uvicorn --factory app.main:create_app` so importing this
    module never reads the environment or opens resources."""
    resolved = settings if settings is not None else Settings()
    logging.basicConfig(level=resolved.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_db_engine(
            resolved.database_url.get_secret_value(),
            connect_timeout_seconds=resolved.database_connect_timeout_seconds,
        )
        app.state.engine = engine
        app.state.session_factory = create_session_factory(engine)
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(title="AI Expense Agent", version="0.1.0", lifespan=lifespan)
    app.state.settings = resolved
    app.state.storage = LocalFileStorage(resolved.storage_local_root)
    # Bearer tokens are development-only (ADR-007; refused in production). Users sign in with
    # a password or an OIDC provider and get a session cookie (ADR-020).
    app.state.authenticator = DevTokenAuthenticator(resolved.dev_auth_tokens)
    app.state.oidc_providers = build_providers(
        resolved.sign_in_providers(), resolved.oidc_timeout_seconds
    )
    # Added innermost first: request IDs are assigned before the CSRF check can answer.
    app.middleware("http")(csrf_middleware)
    app.middleware("http")(request_id_middleware)
    install_error_handlers(app)
    app.include_router(health.router, prefix=API_PREFIX)
    app.include_router(me.router, prefix=API_PREFIX)
    app.include_router(auth.router, prefix=API_PREFIX)
    app.include_router(users.router, prefix=API_PREFIX)
    app.include_router(receipts.router, prefix=API_PREFIX)
    app.include_router(expense_drafts.router, prefix=API_PREFIX)
    app.include_router(expense_assessments.router, prefix=API_PREFIX)
    app.include_router(expense_categories.router, prefix=API_PREFIX)
    app.include_router(policy_sets.router, prefix=API_PREFIX)
    app.include_router(expense_claims.router, prefix=API_PREFIX)
    app.include_router(approvals.router, prefix=API_PREFIX)
    return app
