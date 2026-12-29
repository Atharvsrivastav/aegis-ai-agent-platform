"""FastAPI application factory and entrypoint."""

import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response

from app.api.routes.agents import router as agents_router
from app.api.routes.alerts import router as alerts_router
from app.api.routes.auth import router as auth_router
from app.api.routes.evaluations import router as evaluations_router
from app.api.routes.health import router as health_router
from app.api.routes.jobs import router as jobs_router
from app.api.routes.observability import router as observability_router
from app.api.routes.organizations import router as organizations_router
from app.api.routes.providers import router as providers_router
from app.api.routes.tools import router as tools_router
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, request_id_var
from app.db.session import (
    create_db_engine,
    create_session_factory,
    verify_runtime_db_role_least_privilege,
)

_http_logger = logging.getLogger("aegis.http")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the AEGIS FastAPI application."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings)

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        engine = create_db_engine(resolved_settings)
        try:
            verify_runtime_db_role_least_privilege(engine, resolved_settings)
        except Exception:
            engine.dispose()
            raise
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

    @application.middleware("http")
    async def request_logging_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        req_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        token = request_id_var.set(req_id)
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
            _http_logger.exception(
                "HTTP request failed",
                extra={
                    "method": request.method,
                    "route": request.url.path,
                    "status_code": 500,
                    "duration_ms": duration_ms,
                },
            )
            request_id_var.reset(token)
            raise
        duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
        response.headers["X-Request-ID"] = req_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        if request.url.path.startswith("/api/v1/"):
            response.headers["Cache-Control"] = "no-store"
        _http_logger.info(
            "HTTP request completed",
            extra={
                "method": request.method,
                "route": request.url.path,
                "status_code": response.status_code,
                "duration_ms": duration_ms,
            },
        )
        request_id_var.reset(token)
        return response

    application.include_router(health_router)
    application.include_router(agents_router)
    application.include_router(alerts_router)
    application.include_router(auth_router)
    application.include_router(evaluations_router)
    application.include_router(jobs_router)
    application.include_router(observability_router)
    application.include_router(organizations_router)
    application.include_router(providers_router)
    application.include_router(tools_router)

    return application


app = create_app()
