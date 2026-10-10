import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.middleware import request_id_middleware
from app.api.routes import health
from app.config import Settings
from app.persistence.db import create_db_engine, create_session_factory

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
    app.middleware("http")(request_id_middleware)
    app.include_router(health.router, prefix=API_PREFIX)
    return app
