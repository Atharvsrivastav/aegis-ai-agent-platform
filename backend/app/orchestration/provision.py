"""Provisioning, rotation, and revocation for database-verified worker identities (M8.2A)."""

import argparse
import logging
import os
import re
import time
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

logger = logging.getLogger(__name__)

_VALID_PG_IDENT = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,62}$")

_EXEC_DOMAIN_RW_TABLES: tuple[str, ...] = (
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
)

_EXEC_DOMAIN_RO_TABLES: tuple[str, ...] = (
    "organizations",
    "model_pricings",
)


class UnsafePostgresRoleError(ValueError):
    """Raised when an existing PostgreSQL role violates least-privilege requirements."""


class UnsafeRoleOwnershipError(UnsafePostgresRoleError):
    """Raised when a worker role (directly or via inheritance) owns PG objects or schemas."""


class RevokedIdentityReuseError(ValueError):
    """Raised when provisioning or rotation attempts to silently reuse a revoked identity."""


class RoleRevocationError(RuntimeError):
    """Raised when database-level worker principal revocation fails (fail-closed)."""


class EffectivePrivilegeError(RoleRevocationError):
    """Raised when effective PostgreSQL privileges remain after revocation (e.g. PUBLIC)."""


def _validate_pg_identifier(name: str) -> str:
    if not _VALID_PG_IDENT.fullmatch(name):
        raise ValueError(f"Invalid PostgreSQL identifier: '{name}'.")
    return name


def _find_pg_role_ownership(db: Session, *, db_role: str) -> list[tuple[str, str, str]]:
    """Return (object_kind, qualified_name, owner_role) owned directly or via inheritance."""
    ident = _validate_pg_identifier(db_role)
    rows = db.execute(
        text(
            "WITH RECURSIVE role_tree AS ("
            "  SELECT r.oid, r.rolname FROM pg_roles r WHERE r.rolname = :rname "
            "  UNION "
            "  SELECT r.oid, r.rolname FROM pg_auth_members m "
            "  JOIN role_tree rt ON rt.oid = m.member "
            "  JOIN pg_roles r ON r.oid = m.roleid"
            ") "
            "SELECT 'schema' AS kind, ns.nspname AS qname, rt.rolname AS owner "
            "FROM pg_namespace ns "
            "JOIN role_tree rt ON rt.oid = ns.nspowner "
            "WHERE ns.nspname NOT LIKE 'pg_%' AND ns.nspname <> 'information_schema' "
            "UNION ALL "
            "SELECT 'database' AS kind, d.datname AS qname, rt.rolname AS owner "
            "FROM pg_database d "
            "JOIN role_tree rt ON rt.oid = d.datdba "
            "WHERE d.datname = current_database() "
            "UNION ALL "
            "SELECT CASE c.relkind "
            "  WHEN 'r' THEN 'table' WHEN 'p' THEN 'table' "
            "  WHEN 'v' THEN 'view' WHEN 'm' THEN 'materialized_view' "
            "  WHEN 'S' THEN 'sequence' WHEN 'f' THEN 'foreign_table' "
            "  WHEN 'c' THEN 'composite_type' "
            "  ELSE 'relation' END AS kind, "
            "  ns.nspname || '.' || c.relname AS qname, rt.rolname AS owner "
            "FROM pg_class c "
            "JOIN pg_namespace ns ON ns.oid = c.relnamespace "
            "JOIN role_tree rt ON rt.oid = c.relowner "
            "WHERE ns.nspname NOT LIKE 'pg_%' AND ns.nspname <> 'information_schema' "
            "  AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f', 'c') "
            "UNION ALL "
            "SELECT CASE p.prokind WHEN 'p' THEN 'procedure' ELSE 'function' END AS kind, "
            "  ns.nspname || '.' || p.proname AS qname, rt.rolname AS owner "
            "FROM pg_proc p "
            "JOIN pg_namespace ns ON ns.oid = p.pronamespace "
            "JOIN role_tree rt ON rt.oid = p.proowner "
            "WHERE ns.nspname NOT LIKE 'pg_%' AND ns.nspname <> 'information_schema' "
            "UNION ALL "
            "SELECT 'type' AS kind, ns.nspname || '.' || t.typname AS qname, rt.rolname AS owner "
            "FROM pg_type t "
            "JOIN pg_namespace ns ON ns.oid = t.typnamespace "
            "JOIN role_tree rt ON rt.oid = t.typowner "
            "WHERE ns.nspname NOT LIKE 'pg_%' AND ns.nspname <> 'information_schema' "
            "  AND t.typtype IN ('e', 'd', 'r', 'm') "
            "ORDER BY kind, qname"
        ),
        {"rname": ident},
    ).all()
    return [(str(kind), str(qname), str(owner)) for kind, qname, owner in rows]


def _assert_no_pg_ownership(
    db: Session,
    *,
    db_role: str,
    for_revocation: bool = False,
) -> None:
    """Fail closed if db_role (or any inherited role) owns non-system PG objects or schemas."""
    owned = _find_pg_role_ownership(db, db_role=db_role)
    if not owned:
        return
    sample = ", ".join(f"{k} {qn} (owner={own})" for k, qn, own in owned[:5])
    msg = (
        f"PostgreSQL role '{db_role}' owns or inherits ownership of protected objects "
        f"({len(owned)} total: {sample}). Manual ownership transfer to a trusted non-login "
        "owner role is required."
    )
    if for_revocation:
        raise RoleRevocationError(msg)
    raise UnsafeRoleOwnershipError(msg)


def _validate_existing_pg_role(db: Session, *, db_role: str, role_kind: str) -> None:
    """Reject existing PostgreSQL roles with unsafe attributes, ownership, or grants."""
    ident = _validate_pg_identifier(db_role)
    attrs = db.execute(
        text(
            "SELECT rolsuper, rolcreaterole, rolcreatedb, "
            "rolreplication, rolbypassrls, rolcanlogin "
            "FROM pg_roles WHERE rolname = :rname"
        ),
        {"rname": ident},
    ).one_or_none()
    if attrs is None:
        raise UnsafePostgresRoleError(f"Role '{ident}' does not exist.")

    rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls, rolcanlogin = attrs
    if not bool(rolcanlogin):
        raise UnsafePostgresRoleError(
            f"Existing role '{ident}' has NOLOGIN; refusing to reactivate disabled role."
        )

    flag_names = ("SUPERUSER", "CREATEROLE", "CREATEDB", "REPLICATION", "BYPASSRLS")
    flag_vals = (rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls)
    bad_flags = [label for label, val in zip(flag_names, flag_vals, strict=True) if bool(val)]
    if bad_flags:
        raise UnsafePostgresRoleError(
            f"Existing role '{ident}' has forbidden attributes: {', '.join(bad_flags)}."
        )

    _assert_no_pg_ownership(db, db_role=ident, for_revocation=False)

    non_sys_schemas = [
        str(row[0])
        for row in db.execute(
            text(
                "SELECT nspname FROM pg_namespace "
                "WHERE nspname NOT LIKE 'pg_%' AND nspname <> 'information_schema' "
                "ORDER BY nspname"
            )
        ).all()
    ]
    for sch in non_sys_schemas:
        if bool(
            db.scalar(
                text("SELECT has_schema_privilege(:rname, :sch, 'CREATE')"),
                {"rname": ident, "sch": sch},
            )
        ):
            raise UnsafePostgresRoleError(
                f"Existing role '{ident}' has CREATE privilege on schema '{sch}'."
            )

    memberships = {
        str(row[0])
        for row in db.execute(
            text(
                "WITH RECURSIVE role_tree AS ("
                "  SELECT m.roleid "
                "  FROM pg_auth_members m "
                "  JOIN pg_roles u ON u.oid = m.member "
                "  WHERE u.rolname = :rname "
                "  UNION "
                "  SELECT m.roleid "
                "  FROM pg_auth_members m "
                "  JOIN role_tree rt ON rt.roleid = m.member"
                ") "
                "SELECT r.rolname FROM pg_roles r JOIN role_tree rt ON rt.roleid = r.oid"
            ),
            {"rname": ident},
        ).all()
    }

    if role_kind == "queue":
        allowed_memberships = {"aegis_queue"}
    elif role_kind == "api":
        allowed_memberships = {"aegis_app"}
    else:
        allowed_memberships = set()
    unexpected = memberships - allowed_memberships
    if unexpected:
        raise UnsafePostgresRoleError(
            f"Existing {role_kind} role '{ident}' has unexpected memberships: "
            f"{', '.join(sorted(unexpected))}."
        )

    if role_kind == "queue":
        forbidden_queue_tables = (
            "execution_jobs",
            *_EXEC_DOMAIN_RW_TABLES,
            *_EXEC_DOMAIN_RO_TABLES,
            "workers",
            "worker_principals",
            "worker_organization_scopes",
            "tenant_db_principals",
            "security_audit_logs",
            "api_rate_limits",
        )
        for tbl_short in forbidden_queue_tables:
            tbl = f"public.{tbl_short}"
            has_tbl = bool(
                db.scalar(
                    text(
                        "SELECT has_table_privilege("
                        ":rname, :tbl, 'SELECT, INSERT, UPDATE, DELETE')"
                    ),
                    {"rname": ident, "tbl": tbl},
                )
            )
            if has_tbl:
                raise UnsafePostgresRoleError(
                    f"Existing queue role '{ident}' has direct table privileges on {tbl}."
                )
        has_reaper_fn = bool(
            db.scalar(
                text(
                    "SELECT has_function_privilege("
                    ":rname, :fn, 'EXECUTE')"
                ),
                {
                    "rname": ident,
                    "fn": (
                        "public.aegis_recover_expired_leases("
                        "integer, double precision, double precision)"
                    ),
                },
            )
        )
        if has_reaper_fn:
            raise UnsafePostgresRoleError(
                f"Existing queue role '{ident}' has EXECUTE privilege on reaper recovery."
            )
    elif role_kind == "api":
        api_fn_rows = db.execute(
            text(
                "SELECT p.oid::regprocedure::text "
                "FROM pg_proc p "
                "JOIN pg_namespace ns ON ns.oid = p.pronamespace "
                "WHERE ns.nspname = 'public' "
                "  AND (p.proname LIKE 'aegis\\_%' ESCAPE '\\' "
                "       OR p.proname = '_aegis_resolve_active_worker') "
                "ORDER BY 1"
            )
        ).all()
        for (fn_sig,) in api_fn_rows:
            if bool(
                db.scalar(
                    text("SELECT has_function_privilege(:rname, :fn, 'EXECUTE')"),
                    {"rname": ident, "fn": str(fn_sig)},
                )
            ):
                raise UnsafePostgresRoleError(
                    f"Existing api role '{ident}' has EXECUTE privilege on {fn_sig}."
                )
    elif role_kind == "execution":
        for tbl_short in (
            "execution_jobs",
            "workers",
            "worker_principals",
            "worker_organization_scopes",
            "tenant_db_principals",
            "users",
            "console_sessions",
            "organization_memberships",
            "security_audit_logs",
            "api_rate_limits",
            "login_rate_limits",
        ):
            tbl = f"public.{tbl_short}"
            has_forbidden_tbl = bool(
                db.scalar(
                    text(
                        "SELECT has_table_privilege("
                        ":rname, :tbl, 'SELECT, INSERT, UPDATE, DELETE')"
                    ),
                    {"rname": ident, "tbl": tbl},
                )
            )
            if has_forbidden_tbl:
                raise UnsafePostgresRoleError(
                    f"Existing execution role '{ident}' has direct privileges on {tbl_short}."
                )
        exec_fn_rows = db.execute(
            text(
                "SELECT p.oid::regprocedure::text "
                "FROM pg_proc p "
                "JOIN pg_namespace ns ON ns.oid = p.pronamespace "
                "WHERE ns.nspname = 'public' "
                "  AND (p.proname LIKE 'aegis\\_%' ESCAPE '\\' "
                "       OR p.proname = '_aegis_resolve_active_worker') "
                "ORDER BY 1"
            )
        ).all()
        allowed_exec_fns = {
            "aegis_purge_expired_auth_and_rate_limit_records(timestamp with time zone,integer)",
            (
                "public.aegis_purge_expired_auth_and_rate_limit_records"
                "(timestamp with time zone,integer)"
            ),
        }
        for (fn_sig,) in exec_fn_rows:
            if str(fn_sig) in allowed_exec_fns:
                continue
            has_fn = bool(
                db.scalar(
                    text("SELECT has_function_privilege(:rname, :fn, 'EXECUTE')"),
                    {"rname": ident, "fn": str(fn_sig)},
                )
            )
            if has_fn:
                raise UnsafePostgresRoleError(
                    f"Existing execution role '{ident}' has EXECUTE privilege on {fn_sig}."
                )


def _ensure_pg_role(
    db: Session,
    *,
    db_role: str,
    password: str,
    role_kind: str,
) -> None:
    """Create or validate+update a non-privileged PostgreSQL login role for a worker."""
    ident = _validate_pg_identifier(db_role)
    if "'" in password or "\\" in password or "\x00" in password or not password:
        raise ValueError("Invalid role password.")
    if role_kind not in {"queue", "execution", "api"}:
        raise ValueError(f"Unsupported role_kind '{role_kind}'.")

    q_ident = _quote_pg_ident(ident)
    exists = db.scalar(
        text("SELECT 1 FROM pg_roles WHERE rolname = :rname"),
        {"rname": ident},
    )
    if exists is None:
        db.connection().exec_driver_sql(
            f"CREATE ROLE {q_ident} LOGIN PASSWORD '{password}' "
            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
        )
    else:
        _validate_existing_pg_role(db, db_role=ident, role_kind=role_kind)
        db.connection().exec_driver_sql(
            f"ALTER ROLE {q_ident} WITH LOGIN PASSWORD '{password}'"
        )

    if role_kind == "queue":
        db.execute(text(f"GRANT aegis_queue TO {q_ident}"))
    elif role_kind == "api":
        db.execute(text(f"GRANT aegis_app TO {q_ident}"))
    else:
        db.execute(text(f"REVOKE ALL ON public.execution_jobs FROM {q_ident}"))
        for table_name in _EXEC_DOMAIN_RW_TABLES:
            db.execute(text(f"GRANT SELECT, INSERT, UPDATE ON public.{table_name} TO {q_ident}"))
        for table_name in _EXEC_DOMAIN_RO_TABLES:
            db.execute(text(f"REVOKE INSERT, UPDATE, DELETE ON public.{table_name} FROM {q_ident}"))
            db.execute(text(f"GRANT SELECT ON public.{table_name} TO {q_ident}"))
        has_rls_fn = bool(
            db.scalar(
                text(
                    "SELECT 1 FROM pg_proc p "
                    "JOIN pg_namespace ns ON ns.oid = p.pronamespace "
                    "WHERE ns.nspname = 'public' AND p.proname = '_aegis_rls_org_allowed'"
                )
            )
        )
        if has_rls_fn:
            db.execute(
                text(f"GRANT EXECUTE ON FUNCTION public._aegis_rls_org_allowed(uuid) TO {q_ident}")
            )
        has_purge_fn = bool(
            db.scalar(
                text(
                    "SELECT 1 FROM pg_proc p "
                    "JOIN pg_namespace ns ON ns.oid = p.pronamespace "
                    "WHERE ns.nspname = 'public' "
                    "  AND p.proname = 'aegis_purge_expired_auth_and_rate_limit_records'"
                )
            )
        )
        if has_purge_fn:
            db.execute(
                text(
                    "GRANT EXECUTE ON FUNCTION "
                    "public.aegis_purge_expired_auth_and_rate_limit_records("
                    "TIMESTAMPTZ, INTEGER) "
                    f"TO {q_ident}"
                )
            )


def _quote_pg_ident(ident: str) -> str:
    """Validate and double-quote a PostgreSQL identifier."""
    validated = _validate_pg_identifier(ident)
    return f'"{validated}"'


def _block_pg_role_login(db: Session, *, db_role: str) -> None:
    """Disable login for a PostgreSQL role within the caller's transaction."""
    ident = _validate_pg_identifier(db_role)
    q_ident = _quote_pg_ident(ident)
    exists = db.scalar(
        text("SELECT 1 FROM pg_roles WHERE rolname = :rname"),
        {"rname": ident},
    )
    if exists is None:
        raise RoleRevocationError(f"Cannot revoke missing PostgreSQL role '{ident}'.")
    db.execute(text(f"ALTER ROLE {q_ident} NOLOGIN"))


def _verify_pg_role_login_blocked(db: Session, *, db_role: str) -> None:
    """Verify via pg_roles that rolcanlogin is durably false."""
    ident = _validate_pg_identifier(db_role)
    can_login = db.scalar(
        text("SELECT rolcanlogin FROM pg_roles WHERE rolname = :rname"),
        {"rname": ident},
    )
    if can_login is None:
        raise RoleRevocationError(f"Cannot verify missing PostgreSQL role '{ident}'.")
    if bool(can_login):
        raise RoleRevocationError(
            f"PostgreSQL role '{ident}' still has rolcanlogin=true after login-block commit."
        )


def _terminate_pg_role_sessions(
    db: Session,
    *,
    db_role: str,
    verify_timeout_seconds: float = 2.0,
) -> None:
    """Terminate all active PostgreSQL sessions for db_role and verify zero remain."""
    ident = _validate_pg_identifier(db_role)
    term_rows = db.execute(
        text(
            "SELECT pid, pg_terminate_backend(pid) AS terminated "
            "FROM pg_stat_activity "
            "WHERE usename = :rname AND pid <> pg_backend_pid()"
        ),
        {"rname": ident},
    ).all()
    for pid, terminated in term_rows:
        if not bool(terminated):
            db.execute(text("SELECT pg_stat_clear_snapshot()"))
            still_present = bool(
                db.scalar(
                    text("SELECT 1 FROM pg_stat_activity WHERE pid = :pid AND usename = :rname"),
                    {"pid": pid, "rname": ident},
                )
            )
            if still_present:
                raise RoleRevocationError(
                    f"Failed to terminate active PostgreSQL backend pid={pid} for role '{ident}'."
                )

    deadline = time.monotonic() + verify_timeout_seconds
    while True:
        db.execute(text("SELECT pg_stat_clear_snapshot()"))
        remaining = int(
            db.scalar(
                text(
                    "SELECT COUNT(*) FROM pg_stat_activity "
                    "WHERE usename = :rname AND pid <> pg_backend_pid()"
                ),
                {"rname": ident},
            )
            or 0
        )
        if remaining == 0:
            db.commit()
            return
        if time.monotonic() >= deadline:
            db.commit()
            raise RoleRevocationError(
                f"Active PostgreSQL sessions ({remaining}) remained for role '{ident}' "
                "after termination."
            )
        time.sleep(0.02)


def _revoke_pg_role_privileges(db: Session, *, db_role: str) -> None:
    """Revoke all memberships, object/schema/database grants, and default ACLs for db_role."""
    ident = _validate_pg_identifier(db_role)
    q_ident = _quote_pg_ident(ident)

    # 1. Discover and revoke ALL direct role memberships held by this principal.
    memberships = [
        str(row[0])
        for row in db.execute(
            text(
                "SELECT DISTINCT r.rolname "
                "FROM pg_auth_members m "
                "JOIN pg_roles u ON u.oid = m.member "
                "JOIN pg_roles r ON r.oid = m.roleid "
                "WHERE u.rolname = :rname "
                "ORDER BY r.rolname"
            ),
            {"rname": ident},
        ).all()
    ]
    for parent_role in memberships:
        q_parent = _quote_pg_ident(parent_role)
        db.execute(text(f"REVOKE {q_parent} FROM {q_ident}"))

    # 2. Revoke direct privileges on all non-system schemas (tables, sequences, routines, schema).
    schemas = [
        str(row[0])
        for row in db.execute(
            text(
                "SELECT nspname FROM pg_namespace "
                "WHERE nspname NOT LIKE 'pg_%' AND nspname <> 'information_schema' "
                "ORDER BY nspname"
            )
        ).all()
    ]
    for schema_name in schemas:
        q_schema = _quote_pg_ident(schema_name)
        db.execute(text(f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA {q_schema} FROM {q_ident}"))
        db.execute(
            text(f"REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA {q_schema} FROM {q_ident}")
        )
        db.execute(
            text(f"REVOKE ALL PRIVILEGES ON ALL ROUTINES IN SCHEMA {q_schema} FROM {q_ident}")
        )
        db.execute(text(f"REVOKE ALL PRIVILEGES ON SCHEMA {q_schema} FROM {q_ident}"))

    # 3. Revoke direct database-level privileges for this role.
    db_name = db.scalar(text("SELECT current_database()"))
    if db_name is not None:
        q_db = _quote_pg_ident(str(db_name))
        db.execute(text(f"REVOKE ALL PRIVILEGES ON DATABASE {q_db} FROM {q_ident}"))

    # 4. Revoke any default privileges targeting this role so future objects stay inaccessible.
    obj_type_map = {
        "r": "TABLES",
        "S": "SEQUENCES",
        "f": "FUNCTIONS",
        "T": "TYPES",
        "n": "SCHEMAS",
    }
    default_acls = db.execute(
        text(
            "SELECT DISTINCT grantor.rolname, ns.nspname, d.defaclobjtype::text "
            "FROM pg_default_acl d "
            "JOIN pg_roles grantor ON grantor.oid = d.defaclrole "
            "LEFT JOIN pg_namespace ns ON ns.oid = d.defaclnamespace "
            "CROSS JOIN LATERAL aclexplode(d.defaclacl) acl "
            "JOIN pg_roles grantee ON grantee.oid = acl.grantee "
            "WHERE grantee.rolname = :rname"
        ),
        {"rname": ident},
    ).all()
    for grantor_name, ns_name, obj_code in default_acls:
        acl_target = obj_type_map.get(str(obj_code))
        if acl_target is None:
            continue
        q_grantor = _quote_pg_ident(str(grantor_name))
        if ns_name is not None:
            q_ns = _quote_pg_ident(str(ns_name))
            db.execute(
                text(
                    f"ALTER DEFAULT PRIVILEGES FOR ROLE {q_grantor} IN SCHEMA {q_ns} "
                    f"REVOKE ALL ON {acl_target} FROM {q_ident}"
                )
            )
        else:
            db.execute(
                text(
                    f"ALTER DEFAULT PRIVILEGES FOR ROLE {q_grantor} "
                    f"REVOKE ALL ON {acl_target} FROM {q_ident}"
                )
            )

    # 5. Verify catalog state has zero remaining memberships or default-ACL grants.
    rem_memberships = int(
        db.scalar(
            text(
                "SELECT COUNT(*) FROM pg_auth_members m "
                "JOIN pg_roles u ON u.oid = m.member "
                "WHERE u.rolname = :rname"
            ),
            {"rname": ident},
        )
        or 0
    )
    if rem_memberships > 0:
        raise EffectivePrivilegeError(
            f"PostgreSQL role '{ident}' still retains {rem_memberships} role membership(s)."
        )
    rem_default_acls = int(
        db.scalar(
            text(
                "SELECT COUNT(*) FROM pg_default_acl d "
                "CROSS JOIN LATERAL aclexplode(d.defaclacl) acl "
                "JOIN pg_roles grantee ON grantee.oid = acl.grantee "
                "WHERE grantee.rolname = :rname"
            ),
            {"rname": ident},
        )
        or 0
    )
    if rem_default_acls > 0:
        raise EffectivePrivilegeError(
            f"PostgreSQL role '{ident}' still retains {rem_default_acls} default ACL entry(ies)."
        )

    # 6. Verify effective privileges (including PUBLIC / indirect inheritance) on non-system
    # schemas, tables, sequences, and functions.
    for schema_name in schemas:
        if bool(
            db.scalar(
                text("SELECT has_schema_privilege(:rname, :sch, 'CREATE')"),
                {"rname": ident, "sch": schema_name},
            )
        ):
            via_public = bool(
                db.scalar(
                    text("SELECT has_schema_privilege('public', :sch, 'CREATE')"),
                    {"sch": schema_name},
                )
            )
            src = "PUBLIC grant" if via_public else "direct/inherited grant"
            raise EffectivePrivilegeError(
                f"Revoked role '{ident}' retains effective CREATE on schema '{schema_name}' "
                f"via {src}."
            )

    rel_rows = db.execute(
        text(
            "SELECT ns.nspname || '.' || c.relname, c.relkind::text "
            "FROM pg_class c "
            "JOIN pg_namespace ns ON ns.oid = c.relnamespace "
            "WHERE ns.nspname NOT LIKE 'pg_%' AND ns.nspname <> 'information_schema' "
            "  AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f') "
            "ORDER BY ns.nspname, c.relname"
        )
    ).all()
    for qname, relkind in rel_rows:
        if relkind == "S":
            if bool(
                db.scalar(
                    text("SELECT has_sequence_privilege(:rname, :obj, 'USAGE, SELECT, UPDATE')"),
                    {"rname": ident, "obj": str(qname)},
                )
            ):
                via_public = bool(
                    db.scalar(
                        text(
                            "SELECT has_sequence_privilege('public', :obj, 'USAGE, SELECT, UPDATE')"
                        ),
                        {"obj": str(qname)},
                    )
                )
                src = "PUBLIC grant" if via_public else "direct/inherited/owner grant"
                raise EffectivePrivilegeError(
                    f"Revoked role '{ident}' retains effective sequence privilege on '{qname}' "
                    f"via {src}."
                )
        else:
            if bool(
                db.scalar(
                    text(
                        "SELECT has_table_privilege("
                        ":rname, :obj, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE')"
                    ),
                    {"rname": ident, "obj": str(qname)},
                )
            ):
                via_public = bool(
                    db.scalar(
                        text(
                            "SELECT has_table_privilege("
                            "'public', :obj, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE')"
                        ),
                        {"obj": str(qname)},
                    )
                )
                src = "PUBLIC grant" if via_public else "direct/inherited/owner grant"
                raise EffectivePrivilegeError(
                    f"Revoked role '{ident}' retains effective table privilege on '{qname}' "
                    f"via {src}."
                )

    fn_rows = db.execute(
        text(
            "SELECT p.oid::regprocedure::text "
            "FROM pg_proc p "
            "JOIN pg_namespace ns ON ns.oid = p.pronamespace "
            "WHERE ns.nspname NOT LIKE 'pg_%' AND ns.nspname <> 'information_schema' "
            "  AND p.prokind IN ('f', 'p') "
            "  AND p.oid NOT IN (SELECT objid FROM pg_depend WHERE deptype = 'e') "
            "ORDER BY 1"
        )
    ).all()
    for (fn_sig,) in fn_rows:
        if bool(
            db.scalar(
                text("SELECT has_function_privilege(:rname, :fn, 'EXECUTE')"),
                {"rname": ident, "fn": str(fn_sig)},
            )
        ):
            via_public = bool(
                db.scalar(
                    text("SELECT has_function_privilege('public', :fn, 'EXECUTE')"),
                    {"fn": str(fn_sig)},
                )
            )
            src = "PUBLIC grant" if via_public else "direct/inherited/owner grant"
            raise EffectivePrivilegeError(
                f"Revoked role '{ident}' retains effective EXECUTE privilege on '{fn_sig}' "
                f"via {src}."
            )


def _finalize_pg_role_cleanup(db: Session, *, db_role: str) -> None:
    """Post-termination Stage C verification and idempotent privilege cleanup."""
    _revoke_pg_role_privileges(db, db_role=db_role)


def _disable_pg_role_and_terminate(
    db: Session,
    *,
    db_role: str,
    role_kind: str,
) -> None:
    """Disable login, revoke all memberships/grants, and terminate active PG sessions."""
    _ = role_kind
    _block_pg_role_login(db, db_role=db_role)
    _revoke_pg_role_privileges(db, db_role=db_role)
    _terminate_pg_role_sessions(db, db_role=db_role)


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
    allow_reactivate_worker: bool = False,
) -> Worker:
    """Provision or update a Worker, its queue/execution principals, and org scopes."""
    _validate_pg_identifier(queue_db_role)
    _validate_pg_identifier(exec_db_role)
    if queue_db_role == exec_db_role:
        raise ValueError("queue_db_role and exec_db_role must be distinct.")

    now = datetime.now(UTC)
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    try:
        worker = db.scalar(select(Worker).where(Worker.name == worker_name))
        if worker is None:
            worker = Worker(name=worker_name, status="active", created_at=now, updated_at=now)
            db.add(worker)
            db.flush()
        else:
            if worker.status == "revoked" and not allow_reactivate_worker:
                raise RevokedIdentityReuseError(
                    f"Refusing to silently reactivate revoked worker '{worker_name}'; "
                    "pass allow_reactivate_worker=True for explicit administrative reactivation."
                )
            worker.status = "active"
            worker.updated_at = now

        for role_kind, db_role in (("queue", queue_db_role), ("execution", exec_db_role)):
            existing_role = db.scalar(
                select(WorkerPrincipal).where(WorkerPrincipal.db_role == db_role)
            )
            if existing_role is not None:
                if existing_role.worker_id != worker.id or existing_role.role_kind != role_kind:
                    raise ValueError(
                        f"Principal '{db_role}' is already bound to another worker or role_kind."
                    )
                if existing_role.status == "revoked":
                    raise RevokedIdentityReuseError(
                        f"Refusing to reuse previously revoked principal '{db_role}'. "
                        "Provision a new role name."
                    )

        if create_pg_roles and is_pg:
            if not queue_password or not exec_password:
                raise ValueError(
                    "queue_password and exec_password are required for PG role creation."
                )
            _ensure_pg_role(db, db_role=queue_db_role, password=queue_password, role_kind="queue")
            _ensure_pg_role(db, db_role=exec_db_role, password=exec_password, role_kind="execution")

        for role_kind, db_role in (("queue", queue_db_role), ("execution", exec_db_role)):
            active_existing = db.scalar(
                select(WorkerPrincipal).where(
                    WorkerPrincipal.worker_id == worker.id,
                    WorkerPrincipal.role_kind == role_kind,
                    WorkerPrincipal.status == "active",
                )
            )
            if active_existing is not None and active_existing.db_role != db_role:
                raise ValueError(
                    f"Worker '{worker_name}' already has an active {role_kind} principal "
                    f"('{active_existing.db_role}'); use rotate_worker_principal() to replace it."
                )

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

        db.commit()
        db.refresh(worker)
        return worker
    except Exception:
        db.rollback()
        raise


def rotate_worker_principal(
    db: Session,
    *,
    worker_name: str,
    role_kind: str,
    new_db_role: str,
    new_password: str | None = None,
    create_pg_role: bool = False,
) -> WorkerPrincipal:
    """Safely rotate a worker principal using staged login-block, termination, and cleanup."""
    _validate_pg_identifier(new_db_role)
    if role_kind not in {"queue", "execution"}:
        raise ValueError("role_kind must be 'queue' or 'execution'.")

    now = datetime.now(UTC)
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    old_role_name: str | None = None

    # Stage A (Tx 1): Provision new PG role, block old PG role login, revoke old principal,
    # and activate new principal atomically.
    try:
        stmt = select(Worker).where(Worker.name == worker_name)
        if is_pg:
            stmt = stmt.with_for_update()
        worker = db.scalar(stmt)
        if worker is None:
            raise ValueError(f"Worker '{worker_name}' not found.")
        if worker.status != "active":
            raise ValueError(f"Cannot rotate principal for revoked worker '{worker_name}'.")

        old_principal = db.scalar(
            select(WorkerPrincipal).where(
                WorkerPrincipal.worker_id == worker.id,
                WorkerPrincipal.role_kind == role_kind,
                WorkerPrincipal.status == "active",
            )
        )
        old_role_name = old_principal.db_role if old_principal is not None else None
        if old_role_name == new_db_role:
            raise ValueError("Replacement principal db_role must differ from current active role.")

        existing_new = db.scalar(
            select(WorkerPrincipal).where(WorkerPrincipal.db_role == new_db_role)
        )
        if existing_new is not None:
            if existing_new.worker_id != worker.id or existing_new.role_kind != role_kind:
                raise ValueError(
                    f"Principal '{new_db_role}' is already bound to another worker or role_kind."
                )
            if existing_new.status == "revoked":
                raise RevokedIdentityReuseError(
                    f"Refusing to reuse previously revoked principal '{new_db_role}'."
                )

        if create_pg_role and is_pg:
            if not new_password:
                raise ValueError("new_password is required when create_pg_role=True.")
            _ensure_pg_role(db, db_role=new_db_role, password=new_password, role_kind=role_kind)
            if old_role_name is not None:
                _assert_no_pg_ownership(db, db_role=old_role_name, for_revocation=True)
                _block_pg_role_login(db, db_role=old_role_name)
                _revoke_pg_role_privileges(db, db_role=old_role_name)

        if old_principal is not None:
            old_principal.status = "revoked"
            old_principal.revoked_at = now
            old_principal.updated_at = now
            db.flush()

        if existing_new is None:
            new_principal = WorkerPrincipal(
                db_role=new_db_role,
                worker_id=worker.id,
                role_kind=role_kind,
                status="active",
                created_at=now,
                updated_at=now,
            )
            db.add(new_principal)
        else:
            existing_new.status = "active"
            existing_new.revoked_at = None
            existing_new.updated_at = now
            new_principal = existing_new

        db.commit()
        db.refresh(new_principal)
    except Exception:
        db.rollback()
        raise

    # Stages B & C: Verify durable login block, terminate old sessions, and finalize cleanup.
    if create_pg_role and is_pg and old_role_name is not None:
        try:
            _verify_pg_role_login_blocked(db, db_role=old_role_name)
            db.commit()
            _terminate_pg_role_sessions(db, db_role=old_role_name)
            db.commit()
            _finalize_pg_role_cleanup(db, db_role=old_role_name)
            db.commit()
        except Exception as exc:
            db.rollback()
            if isinstance(exc, RoleRevocationError):
                raise
            raise RoleRevocationError(
                f"Rotated principal to '{new_db_role}' but failed cleanup for old role "
                f"'{old_role_name}' ({type(exc).__name__})."
            ) from exc

    logger.info(
        "worker.principal_rotated worker=%s role_kind=%s old_role=%s new_role=%s",
        worker_name,
        role_kind,
        old_role_name,
        new_db_role,
    )
    return new_principal


def cleanup_revoked_pg_role(db: Session, *, db_role: str) -> None:
    """Idempotently complete PG login block, termination, and grant cleanup for revoked role."""
    ident = _validate_pg_identifier(db_role)
    principal = db.scalar(select(WorkerPrincipal).where(WorkerPrincipal.db_role == ident))
    if principal is None:
        raise ValueError(f"Principal '{ident}' not found.")
    if principal.status != "revoked":
        raise ValueError(f"Refusing cleanup for active principal '{ident}'.")
    if db.bind is None or db.bind.dialect.name != "postgresql":
        return

    try:
        _assert_no_pg_ownership(db, db_role=ident, for_revocation=True)
        _block_pg_role_login(db, db_role=ident)
        _revoke_pg_role_privileges(db, db_role=ident)
        db.commit()
        _verify_pg_role_login_blocked(db, db_role=ident)
        db.commit()
        _terminate_pg_role_sessions(db, db_role=ident)
        db.commit()
        _finalize_pg_role_cleanup(db, db_role=ident)
        db.commit()
    except Exception as exc:
        db.rollback()
        if isinstance(exc, RoleRevocationError):
            raise
        raise RoleRevocationError(
            f"Failed cleanup for revoked role '{ident}' ({type(exc).__name__})."
        ) from exc


def revoke_worker_identity(
    db: Session,
    *,
    worker_name: str,
    manage_pg_roles: bool = True,
) -> Worker:
    """Multi-stage fail-closed revocation: durable login block -> session kill -> grant cleanup."""
    now = datetime.now(UTC)
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    principal_roles: list[str] = []

    # Stage A (Tx 1): Revoke application identity, clear active leases, and durably block PG login.
    try:
        worker = db.scalar(select(Worker).where(Worker.name == worker_name))
        if worker is None:
            raise ValueError(f"Worker '{worker_name}' not found.")

        if is_pg:
            # Lock running jobs BEFORE workers FOR UPDATE to match aegis_renew_lease lock order
            # (execution_jobs -> workers) and prevent AB-BA deadlocks during concurrent renewal.
            db.scalars(
                select(ExecutionJob.id)
                .where(
                    ExecutionJob.worker_id == worker.name,
                    ExecutionJob.status == "running",
                )
                .order_by(ExecutionJob.id.asc())
                .with_for_update()
            ).all()
            worker = db.scalar(
                select(Worker).where(Worker.name == worker_name).with_for_update()
            )
            if worker is None:
                raise ValueError(f"Worker '{worker_name}' not found.")

        principals = list(
            db.scalars(
                select(WorkerPrincipal).where(WorkerPrincipal.worker_id == worker.id)
            ).all()
        )
        principal_roles = [p.db_role for p in principals]

        if manage_pg_roles and is_pg:
            for role_name in principal_roles:
                _assert_no_pg_ownership(db, db_role=role_name, for_revocation=True)
                _block_pg_role_login(db, db_role=role_name)
                _revoke_pg_role_privileges(db, db_role=role_name)

        worker.status = "revoked"
        worker.updated_at = now
        for principal in principals:
            if principal.status != "revoked":
                principal.status = "revoked"
                principal.revoked_at = now
                principal.updated_at = now

        db.execute(
            update(ExecutionJob)
            .where(
                ExecutionJob.worker_id == worker.name,
                ExecutionJob.status == "running",
            )
            .values(lease_token_hash=None, lease_expires_at=now, updated_at=now)
        )

        db.commit()
    except Exception as exc:
        db.rollback()
        if isinstance(exc, (ValueError, RoleRevocationError)):
            raise
        raise RoleRevocationError(
            f"Failed to revoke worker '{worker_name}' ({type(exc).__name__})."
        ) from exc

    # Stage B & Stage C (only after Stage A NOLOGIN + app revocation are durably committed).
    if manage_pg_roles and is_pg and principal_roles:
        try:
            for role_name in principal_roles:
                _verify_pg_role_login_blocked(db, db_role=role_name)
            db.commit()

            for role_name in principal_roles:
                _terminate_pg_role_sessions(db, db_role=role_name)
            db.commit()

            for role_name in principal_roles:
                _finalize_pg_role_cleanup(db, db_role=role_name)
            db.commit()
        except Exception as exc:
            db.rollback()
            if isinstance(exc, RoleRevocationError):
                raise
            raise RoleRevocationError(
                f"Worker '{worker_name}' login disabled and status revoked, but post-block "
                f"cleanup failed ({type(exc).__name__})."
            ) from exc

    db.refresh(worker)
    logger.warning(
        "worker.identity_revoked worker=%s principals=%d",
        worker_name,
        len(principal_roles),
    )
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


def provision_api_identity(
    db: Session,
    *,
    db_role: str = "aegis_api",
    password: str,
) -> str:
    """Create or validate a least-privilege NOBYPASSRLS login role in aegis_app for API."""
    ident = _validate_pg_identifier(db_role)
    _ensure_pg_role(db, db_role=ident, password=password, role_kind="api")
    db.commit()
    return ident


def provision_scheduler_identity(
    db: Session,
    *,
    db_role: str = "aegis_scheduler",
    password: str,
) -> str:
    """Idempotently create or validate the least-privilege scheduler DB role.

    Applies ONLY the verified minimum grants required by ``scheduler_runner.py`` while
    preserving ``NOINHERIT``, ``NOBYPASSRLS``, and ``FORCE RLS``. Fails closed if an
    existing role holds ``SUPERUSER``, ``BYPASSRLS``, ``CREATEROLE``, or ``CREATEDB``.
    """
    ident = _validate_pg_identifier(db_role)
    if not password:
        raise ValueError("Scheduler role password must not be empty.")

    row = db.execute(
        text(
            "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication "
            "FROM pg_roles WHERE rolname = :r"
        ),
        {"r": ident},
    ).one_or_none()
    if row is not None:
        rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication = row
        forbidden: list[str] = []
        if rolsuper:
            forbidden.append("SUPERUSER")
        if rolbypassrls:
            forbidden.append("BYPASSRLS")
        if rolcreaterole:
            forbidden.append("CREATEROLE")
        if rolcreatedb:
            forbidden.append("CREATEDB")
        if rolreplication:
            forbidden.append("REPLICATION")
        if forbidden:
            raise RuntimeError(
                f"Existing scheduler role '{ident}' has forbidden privilege(s): "
                f"{', '.join(forbidden)}."
            )
        # Fail closed on unexpected role memberships
        memberships: list[str] = list(
            db.execute(
                text(
                    "SELECT r.rolname FROM pg_auth_members m "
                    "JOIN pg_roles r ON r.oid = m.roleid "
                    "JOIN pg_roles mem ON mem.oid = m.member "
                    "WHERE mem.rolname = :r"
                ),
                {"r": ident},
            )
            .scalars()
            .all()
        )
        if memberships:
            raise RuntimeError(
                f"Existing scheduler role '{ident}' has unexpected role membership(s): "
                f"{', '.join(sorted(memberships))}."
            )
        # Fail closed on excessive grants to sensitive tables or DELETE privileges
        excessive: list[str] = []
        for tbl in ("users", "agent_runs", "execution_traces", "security_audit_logs"):
            has_sel = bool(
                db.execute(
                    text("SELECT has_table_privilege(:r, :t, 'SELECT')"),
                    {"r": ident, "t": f"public.{tbl}"},
                ).scalar_one()
            )
            if has_sel:
                excessive.append(f"SELECT on {tbl}")
        if bool(
            db.execute(
                text("SELECT has_table_privilege(:r, 'public.alert_rules', 'DELETE')"),
                {"r": ident},
            ).scalar_one()
        ):
            excessive.append("DELETE on alert_rules")
        if excessive:
            raise RuntimeError(
                f"Existing scheduler role '{ident}' has excessive grant(s): "
                f"{', '.join(excessive)}."
            )
        db.execute(
            text(
                "SELECT set_config('aegis.tmp_pw', :pw, true)"
            ),
            {"pw": password},
        )
        db.execute(
            text(
                f"DO $$ BEGIN EXECUTE format("
                f"'ALTER ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                f"NOBYPASSRLS NOINHERIT PASSWORD %L', "
                f"'{ident}', current_setting('aegis.tmp_pw')); END $$;"
            )
        )
    else:
        db.execute(
            text("SELECT set_config('aegis.tmp_pw', :pw, true)"),
            {"pw": password},
        )
        db.execute(
            text(
                f"DO $$ BEGIN EXECUTE format("
                f"'CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                f"NOBYPASSRLS NOINHERIT PASSWORD %L', "
                f"'{ident}', current_setting('aegis.tmp_pw')); END $$;"
            )
        )

    # Reconcile known legacy PR #54 direct-table and RLS-helper grants before applying
    # the RPC-only least-privilege profile.
    for legacy_tbl in (
        "public.organizations",
        "public.alert_rules",
        "public.webhook_deliveries",
        "public.execution_jobs",
    ):
        db.execute(text(f"REVOKE ALL PRIVILEGES ON TABLE {legacy_tbl} FROM {ident}"))
    db.execute(
        text(f"REVOKE EXECUTE ON FUNCTION public._aegis_rls_org_allowed(UUID) FROM {ident}")
    )

    db.execute(text(f"GRANT USAGE ON SCHEMA public TO {ident}"))
    db.execute(
        text(
            "GRANT EXECUTE ON FUNCTION "
            "public.aegis_scheduler_enqueue_due_alert_evaluations(TIMESTAMPTZ, INTEGER) "
            f"TO {ident}"
        )
    )
    db.execute(
        text(
            "GRANT EXECUTE ON FUNCTION "
            "public.aegis_scheduler_enqueue_due_webhook_deliveries(TIMESTAMPTZ, INTEGER) "
            f"TO {ident}"
        )
    )
    db.execute(
        text(
            "GRANT EXECUTE ON FUNCTION "
            "public.aegis_scheduler_enqueue_retention_cleanup(TIMESTAMPTZ, INTEGER) "
            f"TO {ident}"
        )
    )
    db.commit()
    return ident


def provision_reaper_identity(
    db: Session,
    *,
    db_role: str = "aegis_reaper_svc",
    password: str,
) -> str:
    """Idempotently create or validate a least-privilege reaper LOGIN role in ``aegis_reaper``.

    Grants only ``USAGE ON SCHEMA public`` and membership in ``aegis_reaper`` (which holds
    ``EXECUTE`` on ``public.aegis_recover_expired_leases``). Fails closed if an existing role
    has elevated attributes, unexpected memberships, or direct table/queue grants.
    """
    ident = _validate_pg_identifier(db_role)
    if ident == "aegis_reaper":
        raise ValueError("db_role must be a dedicated LOGIN role, not 'aegis_reaper'.")
    if not password:
        raise ValueError("Reaper role password must not be empty.")

    row = db.execute(
        text(
            "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication "
            "FROM pg_roles WHERE rolname = :r"
        ),
        {"r": ident},
    ).one_or_none()
    if row is not None:
        rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication = row
        forbidden: list[str] = []
        if rolsuper:
            forbidden.append("SUPERUSER")
        if rolbypassrls:
            forbidden.append("BYPASSRLS")
        if rolcreaterole:
            forbidden.append("CREATEROLE")
        if rolcreatedb:
            forbidden.append("CREATEDB")
        if rolreplication:
            forbidden.append("REPLICATION")
        if forbidden:
            raise UnsafePostgresRoleError(
                f"Existing reaper role '{ident}' has forbidden privilege(s): "
                f"{', '.join(forbidden)}."
            )
        memberships: set[str] = {
            str(m_row[0])
            for m_row in db.execute(
                text(
                    "WITH RECURSIVE role_tree AS ("
                    "  SELECT m.roleid "
                    "  FROM pg_auth_members m "
                    "  JOIN pg_roles u ON u.oid = m.member "
                    "  WHERE u.rolname = :r "
                    "  UNION "
                    "  SELECT m.roleid "
                    "  FROM pg_auth_members m "
                    "  JOIN role_tree rt ON rt.roleid = m.member"
                    ") "
                    "SELECT r.rolname FROM pg_roles r JOIN role_tree rt ON rt.roleid = r.oid"
                ),
                {"r": ident},
            ).all()
        }
        unexpected = memberships - {"aegis_reaper"}
        if unexpected:
            raise UnsafePostgresRoleError(
                f"Existing reaper role '{ident}' has unexpected role membership(s): "
                f"{', '.join(sorted(unexpected))}."
            )
        if bool(
            db.scalar(
                text("SELECT has_schema_privilege(:r, 'public', 'CREATE')"),
                {"r": ident},
            )
        ):
            raise UnsafePostgresRoleError(
                f"Existing reaper role '{ident}' has CREATE privilege on schema public."
            )
        if bool(
            db.scalar(
                text("SELECT has_database_privilege(:r, current_database(), 'CREATE')"),
                {"r": ident},
            )
        ):
            raise UnsafePostgresRoleError(
                f"Existing reaper role '{ident}' has CREATE privilege on current database."
            )
        owned_dbs: list[str] = [
            str(r[0])
            for r in db.execute(
                text(
                    "SELECT d.datname FROM pg_database d "
                    "JOIN pg_roles r ON r.oid = d.datdba WHERE r.rolname = :r"
                ),
                {"r": ident},
            ).all()
        ]
        if owned_dbs:
            raise UnsafePostgresRoleError(
                f"Existing reaper role '{ident}' owns database(s): {', '.join(owned_dbs)}."
            )
        owned_schemas: list[str] = [
            str(r[0])
            for r in db.execute(
                text(
                    "SELECT n.nspname FROM pg_namespace n "
                    "JOIN pg_roles r ON r.oid = n.nspowner WHERE r.rolname = :r"
                ),
                {"r": ident},
            ).all()
        ]
        if owned_schemas:
            raise UnsafePostgresRoleError(
                f"Existing reaper role '{ident}' owns schema(s): {', '.join(owned_schemas)}."
            )
        owned_procs: list[str] = [
            str(r[0])
            for r in db.execute(
                text(
                    "SELECT p.oid::regprocedure::text FROM pg_proc p "
                    "JOIN pg_roles r ON r.oid = p.proowner WHERE r.rolname = :r"
                ),
                {"r": ident},
            ).all()
        ]
        if owned_procs:
            raise UnsafePostgresRoleError(
                f"Existing reaper role '{ident}' owns routine(s): {', '.join(owned_procs)}."
            )
        owned_objs: list[str] = [
            str(r[0])
            for r in db.execute(
                text(
                    "SELECT c.relname FROM pg_class c "
                    "JOIN pg_roles r ON r.oid = c.relowner "
                    "WHERE r.rolname = :r"
                ),
                {"r": ident},
            ).all()
        ]
        if owned_objs:
            raise UnsafePostgresRoleError(
                f"Existing reaper role '{ident}' owns relation(s): "
                f"{', '.join(str(o) for o in owned_objs)}."
            )
        all_relations: list[str] = [
            str(r[0])
            for r in db.execute(
                text(
                    "SELECT c.relname FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' "
                    "  AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
                    "ORDER BY 1"
                )
            ).all()
        ]
        for rel in all_relations:
            if bool(
                db.scalar(
                    text(
                        "SELECT has_table_privilege("
                        ":r, :t, "
                        "'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')"
                    ),
                    {"r": ident, "t": f"public.{rel}"},
                )
            ):
                raise UnsafePostgresRoleError(
                    f"Existing reaper role '{ident}' has direct relation privilege on {rel}."
                )
        all_seqs: list[str] = [
            str(r[0])
            for r in db.execute(
                text(
                    "SELECT c.relname FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relkind = 'S' ORDER BY 1"
                )
            ).all()
        ]
        for seq in all_seqs:
            if bool(
                db.scalar(
                    text("SELECT has_sequence_privilege(:r, :s, 'USAGE, SELECT, UPDATE')"),
                    {"r": ident, "s": f"public.{seq}"},
                )
            ):
                raise UnsafePostgresRoleError(
                    f"Existing reaper role '{ident}' has sequence privilege on {seq}."
                )
        allowed_reaper_fns = {
            "aegis_recover_expired_leases(integer,double precision,double precision)",
            "public.aegis_recover_expired_leases(integer,double precision,double precision)",
        }
        fn_rows = db.execute(
            text(
                "SELECT p.oid::regprocedure::text, p.proname "
                "FROM pg_proc p "
                "JOIN pg_namespace ns ON ns.oid = p.pronamespace "
                "WHERE ns.nspname = 'public' "
                "  AND p.prokind IN ('f', 'p', 'a', 'w') "
                "  AND NOT EXISTS ("
                "    SELECT 1 FROM pg_depend d "
                "    WHERE d.classid = 'pg_proc'::regclass "
                "      AND d.objid = p.oid AND d.deptype = 'e'"
                "  ) "
                "ORDER BY 1"
            )
        ).all()
        for fn_sig, proname in fn_rows:
            fn_sig_str = str(fn_sig)
            if fn_sig_str in allowed_reaper_fns:
                continue
            proname_str = str(proname)
            has_exec = bool(
                db.scalar(
                    text("SELECT has_function_privilege(:r, :fn, 'EXECUTE')"),
                    {"r": ident, "fn": fn_sig_str},
                )
            )
            if not has_exec:
                continue
            if proname_str.startswith("aegis_") or proname_str.startswith("_aegis_"):
                raise UnsafePostgresRoleError(
                    f"Existing reaper role '{ident}' has EXECUTE privilege on {fn_sig_str}."
                )
            via_public = bool(
                db.scalar(
                    text("SELECT has_function_privilege('public', :fn, 'EXECUTE')"),
                    {"fn": fn_sig_str},
                )
            )
            has_explicit_grant = bool(
                db.scalar(
                    text(
                        "WITH RECURSIVE role_tree AS ("
                        "  SELECT oid FROM pg_roles WHERE rolname = :r "
                        "  UNION "
                        "  SELECT m.roleid AS oid "
                        "  FROM pg_auth_members m "
                        "  JOIN role_tree rt ON rt.oid = m.member"
                        ") "
                        "SELECT EXISTS ("
                        "  SELECT 1 "
                        "  FROM pg_proc p2 "
                        "  CROSS JOIN LATERAL aclexplode(p2.proacl) a "
                        "  JOIN role_tree rt ON rt.oid = a.grantee "
                        "  WHERE p2.oid::regprocedure::text = :fn "
                        "    AND p2.proacl IS NOT NULL "
                        "    AND a.privilege_type = 'EXECUTE'"
                        ")"
                    ),
                    {"r": ident, "fn": fn_sig_str},
                )
            )
            if not via_public or has_explicit_grant:
                raise UnsafePostgresRoleError(
                    f"Existing reaper role '{ident}' has EXECUTE privilege on {fn_sig_str}."
                )
        db.execute(text("SELECT set_config('aegis.tmp_pw', :pw, true)"), {"pw": password})
        db.execute(
            text(
                f"DO $$ BEGIN EXECUTE format("
                f"'ALTER ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                f"NOBYPASSRLS NOREPLICATION INHERIT PASSWORD %L', "
                f"'{ident}', current_setting('aegis.tmp_pw')); END $$;"
            )
        )
    else:
        db.execute(text("SELECT set_config('aegis.tmp_pw', :pw, true)"), {"pw": password})
        db.execute(
            text(
                f"DO $$ BEGIN EXECUTE format("
                f"'CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                f"NOBYPASSRLS NOREPLICATION INHERIT PASSWORD %L', "
                f"'{ident}', current_setting('aegis.tmp_pw')); END $$;"
            )
        )

    db.execute(text(f"GRANT aegis_reaper TO {ident}"))
    db.execute(text(f"GRANT USAGE ON SCHEMA public TO {ident}"))
    db.commit()
    return ident


def main() -> None:
    """CLI entrypoint for worker, API, and scheduler database identity provisioning."""
    parser = argparse.ArgumentParser(
        description="Provision AEGIS worker, API, and/or scheduler database identities."
    )
    parser.add_argument("--worker-name", default=None)
    parser.add_argument("--queue-role", default=None)
    parser.add_argument("--exec-role", default=None)
    parser.add_argument("--org-id", action="append", default=[], dest="org_ids")
    parser.add_argument("--queue-password-env", default="AEGIS_WORKER_QUEUE_DB_PASSWORD")
    parser.add_argument("--exec-password-env", default="AEGIS_WORKER_EXEC_DB_PASSWORD")
    parser.add_argument("--create-pg-roles", action="store_true")
    parser.add_argument("--api-role", default=None)
    parser.add_argument("--api-password-env", default="AEGIS_API_DB_PASSWORD")
    parser.add_argument("--scheduler-role", default=None)
    parser.add_argument("--scheduler-password-env", default="AEGIS_SCHEDULER_DB_PASSWORD")
    parser.add_argument("--reaper-role", default=None)
    parser.add_argument("--reaper-password-env", default="AEGIS_REAPER_DB_PASSWORD")
    args = parser.parse_args()

    if (
        args.api_role is None
        and args.scheduler_role is None
        and args.reaper_role is None
        and (args.worker_name is None or args.queue_role is None or args.exec_role is None)
    ):
        parser.error(
            "Provide --api-role (with AEGIS_API_DB_PASSWORD), --scheduler-role "
            "(with AEGIS_SCHEDULER_DB_PASSWORD), --reaper-role "
            "(with AEGIS_REAPER_DB_PASSWORD), and/or --worker-name, "
            "--queue-role, and --exec-role."
        )

    # Validate all required password environment variables BEFORE provisioning anything
    api_pw = os.environ.get(args.api_password_env) if args.api_role is not None else None
    if args.api_role is not None and not api_pw:
        parser.error(
            f"Environment variable {args.api_password_env} must be set when --api-role is provided."
        )
    sched_pw = (
        os.environ.get(args.scheduler_password_env) if args.scheduler_role is not None else None
    )
    if args.scheduler_role is not None and not sched_pw:
        parser.error(
            f"Environment variable {args.scheduler_password_env} must be set "
            "when --scheduler-role is provided."
        )
    reaper_pw = os.environ.get(args.reaper_password_env) if args.reaper_role is not None else None
    if args.reaper_role is not None and not reaper_pw:
        parser.error(
            f"Environment variable {args.reaper_password_env} must be set "
            "when --reaper-role is provided."
        )
    queue_pw = os.environ.get(args.queue_password_env) if args.worker_name is not None else None
    exec_pw = os.environ.get(args.exec_password_env) if args.worker_name is not None else None
    if args.worker_name is not None and args.create_pg_roles and (not queue_pw or not exec_pw):
        parser.error(
            f"Environment variables {args.queue_password_env} and "
            f"{args.exec_password_env} must be set when --create-pg-roles is used."
        )

    raw_org_ids = list(args.org_ids)
    if not raw_org_ids and os.environ.get("AEGIS_WORKER_ORG_IDS"):
        raw_org_ids = [
            item.strip()
            for item in os.environ["AEGIS_WORKER_ORG_IDS"].split(",")
            if item.strip()
        ]

    settings = get_settings()
    engine = create_db_engine(settings)
    factory = create_session_factory(engine)
    try:
        with factory() as db:
            if args.api_role is not None and api_pw is not None:
                api_ident = provision_api_identity(
                    db,
                    db_role=args.api_role,
                    password=api_pw,
                )
                print(f"Provisioned API role '{api_ident}' (NOBYPASSRLS, IN ROLE aegis_app).")
            if args.scheduler_role is not None and sched_pw is not None:
                sched_ident = provision_scheduler_identity(
                    db,
                    db_role=args.scheduler_role,
                    password=sched_pw,
                )
                print(
                    f"Provisioned scheduler role '{sched_ident}' "
                    "(NOINHERIT, NOBYPASSRLS, minimum grants)."
                )
            if args.reaper_role is not None and reaper_pw is not None:
                reaper_ident = provision_reaper_identity(
                    db,
                    db_role=args.reaper_role,
                    password=reaper_pw,
                )
                print(
                    f"Provisioned reaper role '{reaper_ident}' "
                    "(NOBYPASSRLS, IN ROLE aegis_reaper)."
                )
            if args.worker_name is not None:
                worker = provision_worker_identity(
                    db,
                    worker_name=args.worker_name,
                    queue_db_role=args.queue_role,
                    exec_db_role=args.exec_role,
                    organization_ids=[uuid.UUID(oid) for oid in raw_org_ids],
                    queue_password=queue_pw,
                    exec_password=exec_pw,
                    create_pg_roles=args.create_pg_roles,
                )
                print(
                    f"Provisioned worker '{worker.name}' (id={worker.id}, status={worker.status})."
                )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
