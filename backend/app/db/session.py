"""Database engine, session factory, and health check helpers."""

import logging
from collections.abc import Iterator
from typing import Any

from fastapi import Request
from sqlalchemy import Connection, Engine, create_engine, event, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, SessionTransaction, sessionmaker

from app.core.config import Settings

logger = logging.getLogger(__name__)


def create_db_engine(settings: Settings) -> Engine:
    """Create a SQLAlchemy engine configured for the target dialect."""
    engine_kwargs: dict[str, Any] = {
        "echo": settings.db_echo,
        "pool_pre_ping": True,
    }

    if settings.database_url.startswith("sqlite"):
        engine_kwargs["connect_args"] = {"check_same_thread": False}
    else:
        engine_kwargs["pool_size"] = settings.db_pool_size
        engine_kwargs["max_overflow"] = settings.db_max_overflow
        engine_kwargs["connect_args"] = {"connect_timeout": settings.db_connect_timeout}

    return create_engine(settings.database_url, **engine_kwargs)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a SQLAlchemy sessionmaker bound to the given engine."""
    return sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


@event.listens_for(Session, "after_begin")
def _set_tenant_context_after_begin(
    session: Session,
    _transaction: SessionTransaction,
    connection: Connection,
) -> None:
    """Apply transaction-local PostgreSQL tenant context when session.info carries it."""
    if connection.dialect.name != "postgresql":
        return
    org_id = session.info.get("organization_id")
    if org_id is not None:
        connection.execute(
            text("SELECT set_config('app.current_organization_id', :org_id, true)"),
            {"org_id": str(org_id)},
        )


def get_db_engine(request: Request) -> Engine:
    """Resolve the active SQLAlchemy engine from application state."""
    engine: Engine = request.app.state.engine
    return engine


def get_db(request: Request) -> Iterator[Session]:
    """Yield a scoped database session per request, rolling back on error."""
    session_factory: sessionmaker[Session] = request.app.state.session_factory
    session = session_factory()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.info.pop("organization_id", None)
        session.close()


def verify_runtime_db_role_least_privilege(engine: Engine, settings: Settings) -> None:
    """Fail closed in staging/production if API connects as a superuser or BYPASSRLS role."""
    if settings.environment not in {"staging", "production"}:
        return
    if engine.dialect.name != "postgresql":
        return

    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT current_user, r.rolsuper, r.rolbypassrls, "
                "pg_has_role(current_user, 'aegis_app', 'MEMBER'), "
                "pg_has_role(current_user, 'aegis_queue', 'MEMBER'), "
                "pg_has_role(current_user, 'aegis_reaper', 'MEMBER') "
                "FROM pg_roles r WHERE r.rolname = current_user"
            )
        ).one()

    role_name, is_super, has_bypass, is_app, is_queue, is_reaper = row
    if is_super or has_bypass:
        raise RuntimeError(
            f"Unsafe runtime database role '{role_name}' in {settings.environment}: "
            "API must not connect as a SUPERUSER or BYPASSRLS role."
        )
    if is_queue or is_reaper:
        raise RuntimeError(
            f"Unsafe runtime database role '{role_name}' in {settings.environment}: "
            "API must not connect with queue or reaper role privileges."
        )
    if not is_app:
        raise RuntimeError(
            f"Unsafe runtime database role '{role_name}' in {settings.environment}: "
            "API role must be a member of aegis_app."
        )


def check_database_connection(engine: Engine) -> bool:
    """Verify database connectivity by executing a lightweight SELECT 1 query."""
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return True
    except SQLAlchemyError as exc:
        logger.warning("Database readiness check failed: %s", type(exc).__name__)
        return False
