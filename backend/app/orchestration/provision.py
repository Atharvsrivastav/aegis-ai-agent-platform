"""Provisioning, rotation, and revocation for database-verified worker identities (M8.2A)."""

import argparse
import re
import uuid
from datetime import UTC, datetime

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import create_db_engine, create_session_factory
from app.orchestration.identity_models import (
    Worker,
    WorkerOrganizationScope,
    WorkerPrincipal,
)
from app.orchestration.models import ExecutionJob

_VALID_PG_IDENT = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,62}$")

_EXEC_DOMAIN_TABLES: tuple[str, ...] = (
    "organizations",
    "agent_definitions",
    "agent_runs",
    "execution_traces",
    "execution_spans",
    "tool_policies",
    "tool_audit_logs",
    "evaluation_datasets",
    "evaluation_cases",
    "evaluation_runs",
    "evaluation_results",
    "model_pricings",
)


def _validate_pg_identifier(name: str) -> str:
    if not _VALID_PG_IDENT.fullmatch(name):
        raise ValueError(f"Invalid PostgreSQL identifier: '{name}'.")
    return name


def _ensure_pg_role(
    db: Session,
    *,
    db_role: str,
    password: str,
    role_kind: str,
) -> None:
    """Create or update a non-privileged PostgreSQL login role for a worker."""
    ident = _validate_pg_identifier(db_role)
    if "'" in password or "\x00" in password or not password:
        raise ValueError("Invalid role password.")

    exists = db.scalar(
        text("SELECT 1 FROM pg_roles WHERE rolname = :rname"),
        {"rname": ident},
    )
    if exists is None:
        db.execute(
            text(
                f"CREATE ROLE {ident} LOGIN PASSWORD '{password}' "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
            )
        )
    else:
        db.execute(text(f"ALTER ROLE {ident} WITH LOGIN PASSWORD '{password}'"))

    if role_kind == "queue":
        db.execute(text(f"GRANT aegis_queue TO {ident}"))
    elif role_kind == "execution":
        db.execute(text(f"REVOKE ALL ON execution_jobs FROM {ident}"))
        for table_name in _EXEC_DOMAIN_TABLES:
            db.execute(text(f"GRANT SELECT, INSERT, UPDATE ON public.{table_name} TO {ident}"))
    else:
        raise ValueError(f"Unsupported role_kind '{role_kind}'.")


def provision_worker_identity(
    db: Session,
    *,
    worker_name: str,
    queue_db_role: str,
    exec_db_role: str,
    organization_ids: list[uuid.UUID],
    queue_password: str | None = None,
    exec_password: str | None = None,
    create_pg_roles: bool = False,
) -> Worker:
    """Provision or update a Worker, its queue/execution principals, and org scopes."""
    _validate_pg_identifier(queue_db_role)
    _validate_pg_identifier(exec_db_role)
    if queue_db_role == exec_db_role:
        raise ValueError("queue_db_role and exec_db_role must be distinct.")

    now = datetime.now(UTC)
    worker = db.scalar(select(Worker).where(Worker.name == worker_name))
    if worker is None:
        worker = Worker(name=worker_name, status="active", created_at=now, updated_at=now)
        db.add(worker)
        db.flush()
    else:
        worker.status = "active"
        worker.updated_at = now

    for role_kind, db_role in (("queue", queue_db_role), ("execution", exec_db_role)):
        active_existing = db.scalar(
            select(WorkerPrincipal).where(
                WorkerPrincipal.worker_id == worker.id,
                WorkerPrincipal.role_kind == role_kind,
                WorkerPrincipal.status == "active",
            )
        )
        if active_existing is not None and active_existing.db_role != db_role:
            active_existing.status = "revoked"
            active_existing.revoked_at = now
            active_existing.updated_at = now
            db.flush()

        existing_role = db.scalar(
            select(WorkerPrincipal).where(WorkerPrincipal.db_role == db_role)
        )
        if existing_role is None:
            db.add(
                WorkerPrincipal(
                    db_role=db_role,
                    worker_id=worker.id,
                    role_kind=role_kind,
                    status="active",
                    created_at=now,
                    updated_at=now,
                )
            )
        else:
            if existing_role.worker_id != worker.id or existing_role.role_kind != role_kind:
                raise ValueError(
                    f"Principal '{db_role}' is already bound to another worker or role_kind."
                )
            existing_role.status = "active"
            existing_role.revoked_at = None
            existing_role.updated_at = now

    for org_id in organization_ids:
        scope = db.scalar(
            select(WorkerOrganizationScope).where(
                WorkerOrganizationScope.worker_id == worker.id,
                WorkerOrganizationScope.organization_id == org_id,
            )
        )
        if scope is None:
            db.add(
                WorkerOrganizationScope(
                    worker_id=worker.id,
                    organization_id=org_id,
                    status="active",
                    created_at=now,
                    updated_at=now,
                )
            )
        else:
            scope.status = "active"
            scope.revoked_at = None
            scope.updated_at = now

    if create_pg_roles and db.bind is not None and db.bind.dialect.name == "postgresql":
        if not queue_password or not exec_password:
            raise ValueError("queue_password and exec_password are required for PG role creation.")
        _ensure_pg_role(db, db_role=queue_db_role, password=queue_password, role_kind="queue")
        _ensure_pg_role(db, db_role=exec_db_role, password=exec_password, role_kind="execution")

    db.commit()
    db.refresh(worker)
    return worker


def rotate_worker_principal(
    db: Session,
    *,
    worker_name: str,
    role_kind: str,
    new_db_role: str,
    new_password: str | None = None,
    create_pg_role: bool = False,
) -> WorkerPrincipal:
    """Revoke the active principal for (worker_name, role_kind) and activate new_db_role."""
    _validate_pg_identifier(new_db_role)
    if role_kind not in {"queue", "execution"}:
        raise ValueError("role_kind must be 'queue' or 'execution'.")

    now = datetime.now(UTC)
    worker = db.scalar(select(Worker).where(Worker.name == worker_name))
    if worker is None:
        raise ValueError(f"Worker '{worker_name}' not found.")

    old_principal = db.scalar(
        select(WorkerPrincipal).where(
            WorkerPrincipal.worker_id == worker.id,
            WorkerPrincipal.role_kind == role_kind,
            WorkerPrincipal.status == "active",
        )
    )
    if old_principal is not None:
        old_principal.status = "revoked"
        old_principal.revoked_at = now
        old_principal.updated_at = now
        db.flush()

    new_principal = WorkerPrincipal(
        db_role=new_db_role,
        worker_id=worker.id,
        role_kind=role_kind,
        status="active",
        created_at=now,
        updated_at=now,
    )
    db.add(new_principal)

    if create_pg_role and db.bind is not None and db.bind.dialect.name == "postgresql":
        if not new_password:
            raise ValueError("new_password is required when create_pg_role=True.")
        _ensure_pg_role(db, db_role=new_db_role, password=new_password, role_kind=role_kind)
        if old_principal is not None and _VALID_PG_IDENT.fullmatch(old_principal.db_role):
            db.execute(text(f"ALTER ROLE {old_principal.db_role} NOLOGIN"))

    db.commit()
    db.refresh(new_principal)
    return new_principal


def revoke_worker_identity(db: Session, *, worker_name: str) -> Worker:
    """Revoke a worker, its principals, and synchronously invalidate its active leases."""
    now = datetime.now(UTC)
    stmt = select(Worker).where(Worker.name == worker_name)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    worker = db.scalar(stmt)
    if worker is None:
        raise ValueError(f"Worker '{worker_name}' not found.")

    worker.status = "revoked"
    worker.updated_at = now

    db.execute(
        update(WorkerPrincipal)
        .where(
            WorkerPrincipal.worker_id == worker.id,
            WorkerPrincipal.status == "active",
        )
        .values(status="revoked", revoked_at=now, updated_at=now)
    )
    db.execute(
        update(ExecutionJob)
        .where(
            ExecutionJob.worker_id == worker.name,
            ExecutionJob.status == "running",
        )
        .values(lease_token_hash=None, lease_expires_at=now, updated_at=now)
    )
    db.commit()
    db.refresh(worker)
    return worker


def revoke_worker_org_scope(
    db: Session,
    *,
    worker_name: str,
    organization_id: uuid.UUID,
) -> None:
    """Revoke a worker's authorization for a specific organization."""
    now = datetime.now(UTC)
    worker = db.scalar(select(Worker).where(Worker.name == worker_name))
    if worker is None:
        raise ValueError(f"Worker '{worker_name}' not found.")
    db.execute(
        update(WorkerOrganizationScope)
        .where(
            WorkerOrganizationScope.worker_id == worker.id,
            WorkerOrganizationScope.organization_id == organization_id,
            WorkerOrganizationScope.status == "active",
        )
        .values(status="revoked", revoked_at=now, updated_at=now)
    )
    db.commit()


def main() -> None:
    """CLI entrypoint for worker identity provisioning."""
    parser = argparse.ArgumentParser(description="Provision AEGIS worker database identity.")
    parser.add_argument("--worker-name", required=True)
    parser.add_argument("--queue-role", required=True)
    parser.add_argument("--exec-role", required=True)
    parser.add_argument("--org-id", action="append", default=[], dest="org_ids")
    parser.add_argument("--queue-password", default=None)
    parser.add_argument("--exec-password", default=None)
    parser.add_argument("--create-pg-roles", action="store_true")
    args = parser.parse_args()

    settings = get_settings()
    engine = create_db_engine(settings)
    factory = create_session_factory(engine)
    try:
        with factory() as db:
            worker = provision_worker_identity(
                db,
                worker_name=args.worker_name,
                queue_db_role=args.queue_role,
                exec_db_role=args.exec_role,
                organization_ids=[uuid.UUID(oid) for oid in args.org_ids],
                queue_password=args.queue_password,
                exec_password=args.exec_password,
                create_pg_roles=args.create_pg_roles,
            )
            print(f"Provisioned worker '{worker.name}' (id={worker.id}, status={worker.status}).")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
