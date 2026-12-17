"""FastAPI application factory and entrypoint."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes.agents import router as agents_router
from app.api.routes.auth import router as auth_router
from app.api.routes.console_auth import router as console_auth_router
from app.api.routes.evaluations import router as evaluations_router
from app.api.routes.health import router as health_router
from app.api.routes.jobs import router as jobs_router
from app.api.routes.observability import router as observability_router
from app.api.routes.organizations import router as organizations_router
from app.api.routes.tools import router as tools_router
from app.core.config import Settings, get_settings
from app.db.session import create_db_engine, create_session_factory


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the AEGIS FastAPI application."""
    resolved_settings = settings or get_settings()

    logging.basicConfig(
        level=getattr(logging, resolved_settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        engine = create_db_engine(resolved_settings)
        app_instance.state.engine = engine
        app_instance.state.session_factory = create_session_factory(engine)
        try:
            yield
        finally:
            engine.dispose()

    docs_url = None if resolved_settings.environment == "production" else "/docs"
    redoc_url = None if resolved_settings.environment == "production" else "/redoc"

    application = FastAPI(
        title=resolved_settings.app_name,
        version=resolved_settings.app_version,
        debug=resolved_settings.debug and resolved_settings.environment != "production",
        docs_url=docs_url,
        redoc_url=redoc_url,
        lifespan=lifespan,
    )

    application.dependency_overrides[get_settings] = lambda: resolved_settings
    application.include_router(health_router)
    application.include_router(agents_router)
    application.include_router(auth_router)
    application.include_router(console_auth_router)
    application.include_router(evaluations_router)
    application.include_router(jobs_router)
    application.include_router(observability_router)
    application.include_router(organizations_router)
    application.include_router(tools_router)

    return application


app = create_app()
