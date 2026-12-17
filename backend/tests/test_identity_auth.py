"""Comprehensive M7.1 tests for Argon2id auth, sessions, organizations, and bootstrap."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from alembic import command
from app.auth.passwords import hash_password, verify_password
from app.auth.permissions import Permission, has_permission
from app.cli.bootstrap import main as bootstrap_main
from app.core.config import Settings, get_settings
from app.main import create_app
from app.models.console_auth import ConsoleSession
from app.models.identity import Organization, OrganizationMembership, User
from app.services.auth_service import (
    AuthConflictError,
    update_membership_role_or_status,
)

_API_KEY = "m71-test-api-key-secret"


def _make_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "m71_auth.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("API_KEY", _API_KEY)
    monkeypatch.setenv("ENVIRONMENT", "test")
    get_settings.cache_clear()
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    command.upgrade(alembic_cfg, "head")
    settings = Settings(
        environment="test",
        database_url=db_url,
        api_key=_API_KEY,
        console_login_max_attempts=3,
        console_login_window_seconds=60,
    )
    app = create_app(settings)
    return TestClient(app)


def _headers() -> dict[str, str]:
    return {"X-API-Key": _API_KEY}


def test_argon2id_hashing_and_permission_matrix() -> None:
    hashed = hash_password("CorrectHorseBatteryStaple!9")
    assert hashed.startswith("$argon2id$")
    ok, needs_rehash = verify_password("CorrectHorseBatteryStaple!9", hashed)
    assert ok is True
    assert needs_rehash is False

    bad, _ = verify_password("wrong-password", hashed)
    assert bad is False

    assert has_permission("owner", Permission.ORG_ADMIN) is True
    assert has_permission("admin", Permission.MEMBERS_MANAGE) is True
    assert has_permission("admin", Permission.ORG_ADMIN) is False
    assert has_permission("developer", Permission.AGENTS_EXECUTE) is True
    assert has_permission("developer", Permission.TOOLS_MANAGE) is False
    assert has_permission("viewer", Permission.AGENTS_READ) is True
    assert has_permission("viewer", Permission.AGENTS_WRITE) is False


def test_register_login_logout_replay_and_inactive_user(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _make_client(tmp_path, monkeypatch) as client:
        # 1. Register user + personal org
        reg = client.post(
            "/api/v1/auth/register",
            headers=_headers(),
            json={
                "email": "  Alice.Owner@Example.COM ",
                "password": "StrongPassword!123",
                "full_name": "Alice Owner",
                "organization_name": "Acme Labs",
            },
        )
        assert reg.status_code == 201
        reg_data = reg.json()
        assert reg_data["email"] == "alice.owner@example.com"
        assert "password_hash" not in reg_data

        # 2. Case-insensitive duplicate email rejected
        dup = client.post(
            "/api/v1/auth/register",
            headers=_headers(),
            json={
                "email": "ALICE.OWNER@example.com",
                "password": "AnotherPassword!123",
                "full_name": "Duplicate",
            },
        )
        assert dup.status_code == 409

        # 3. Invalid login + rate limit (3 max attempts -> 4th returns 429)
        c_hash = "a" * 64
        for _ in range(3):
            bad = client.post(
                "/api/v1/auth/login",
                headers=_headers(),
                json={
                    "email": "alice.owner@example.com",
                    "password": "WrongPassword!",
                    "client_hash": c_hash,
                },
            )
            assert bad.status_code == 401

        blocked = client.post(
            "/api/v1/auth/login",
            headers=_headers(),
            json={
                "email": "alice.owner@example.com",
                "password": "StrongPassword!123",
                "client_hash": c_hash,
            },
        )
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) >= 1

        # 4. Valid login with fresh client_hash
        login = client.post(
            "/api/v1/auth/login",
            headers=_headers(),
            json={
                "email": "Alice.Owner@Example.COM",
                "password": "StrongPassword!123",
                "client_hash": "b" * 64,
            },
        )
        assert login.status_code == 200
        body = login.json()
        token = body["session_token"]
        assert token
        assert body["active_organization"]["name"] == "Acme Labs"
        assert body["active_organization"]["role"] == "owner"
        assert body["active_organization"]["is_legacy"] is False

        # 5. /me works with X-Session-Token
        me = client.get(
            "/api/v1/auth/me",
            headers={**_headers(), "X-Session-Token": token},
        )
        assert me.status_code == 200
        assert me.json()["user"]["email"] == "alice.owner@example.com"

        # 6. Logout revokes session and replay is rejected
        out = client.post(
            "/api/v1/auth/logout",
            headers={**_headers(), "X-Session-Token": token},
        )
        assert out.status_code == 200
        assert out.json()["revoked"] is True

        replay = client.get(
            "/api/v1/auth/me",
            headers={**_headers(), "X-Session-Token": token},
        )
        assert replay.status_code == 401

        # 7. Expired session and inactive user rejection
        login2 = client.post(
            "/api/v1/auth/login",
            headers=_headers(),
            json={
                "email": "alice.owner@example.com",
                "password": "StrongPassword!123",
            },
        )
        assert login2.status_code == 200
        token2 = login2.json()["session_token"]

        with client.app.state.session_factory() as db:  # type: ignore[attr-defined]
            sess = db.scalars(
                select(ConsoleSession).where(ConsoleSession.revoked_at.is_(None))
            ).first()
            assert sess is not None
            sess.expires_at = datetime.now(UTC) - timedelta(minutes=1)
            db.commit()

        expired_me = client.get(
            "/api/v1/auth/me",
            headers={**_headers(), "X-Session-Token": token2},
        )
        assert expired_me.status_code == 401

        with client.app.state.session_factory() as db:  # type: ignore[attr-defined]
            user = db.scalar(select(User).where(User.email == "alice.owner@example.com"))
            assert user is not None
            user.status = "inactive"
            db.commit()

        inactive_login = client.post(
            "/api/v1/auth/login",
            headers=_headers(),
            json={
                "email": "alice.owner@example.com",
                "password": "StrongPassword!123",
            },
        )
        assert inactive_login.status_code == 401


def test_org_switching_last_owner_protection_and_change_password(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _make_client(tmp_path, monkeypatch) as client:
        client.post(
            "/api/v1/auth/register",
            headers=_headers(),
            json={
                "email": "multi@example.com",
                "password": "StrongPassword!123",
                "full_name": "Multi Org User",
                "organization_name": "Org One",
            },
        )
        login_a = client.post(
            "/api/v1/auth/login",
            headers=_headers(),
            json={"email": "multi@example.com", "password": "StrongPassword!123"},
        ).json()
        login_b = client.post(
            "/api/v1/auth/login",
            headers=_headers(),
            json={"email": "multi@example.com", "password": "StrongPassword!123"},
        ).json()
        token_a = login_a["session_token"]
        token_b = login_b["session_token"]
        org_one_id = uuid.UUID(login_a["active_organization_id"])

        # Add a second org membership and a third non-member org
        with client.app.state.session_factory() as db:  # type: ignore[attr-defined]
            user = db.scalar(select(User).where(User.email == "multi@example.com"))
            assert user is not None
            org_two = Organization(name="Org Two", slug="org-two", status="active")
            org_three = Organization(name="Org Three", slug="org-three", status="active")
            db.add_all([org_two, org_three])
            db.flush()
            db.add(
                OrganizationMembership(
                    organization_id=org_two.id,
                    user_id=user.id,
                    role="developer",
                    status="active",
                )
            )
            db.commit()
            org_two_id = org_two.id
            org_three_id = org_three.id
            user_id = user.id

            # Last active Owner cannot be demoted or revoked
            with pytest.raises(AuthConflictError):
                update_membership_role_or_status(
                    db,
                    organization_id=org_one_id,
                    user_id=user_id,
                    new_role="admin",
                )
            with pytest.raises(AuthConflictError):
                update_membership_role_or_status(
                    db,
                    organization_id=org_one_id,
                    user_id=user_id,
                    new_status="revoked",
                )

        # Switch to Org Two succeeds
        sw_ok = client.post(
            "/api/v1/auth/switch-organization",
            headers={**_headers(), "X-Session-Token": token_a},
            json={"organization_id": str(org_two_id)},
        )
        assert sw_ok.status_code == 200
        assert sw_ok.json()["active_organization"]["slug"] == "org-two"
        assert sw_ok.json()["active_organization"]["role"] == "developer"

        # Switch to non-member Org Three is rejected (403)
        sw_bad = client.post(
            "/api/v1/auth/switch-organization",
            headers={**_headers(), "X-Session-Token": token_a},
            json={"organization_id": str(org_three_id)},
        )
        assert sw_bad.status_code == 403

        # Change password revokes other active sessions (token_b)
        chg = client.post(
            "/api/v1/auth/change-password",
            headers={**_headers(), "X-Session-Token": token_a},
            json={
                "current_password": "StrongPassword!123",
                "new_password": "EvenStrongerPassword!456",
            },
        )
        assert chg.status_code == 204
        assert (
            client.get(
                "/api/v1/auth/me",
                headers={**_headers(), "X-Session-Token": token_a},
            ).status_code
            == 200
        )
        assert (
            client.get(
                "/api/v1/auth/me",
                headers={**_headers(), "X-Session-Token": token_b},
            ).status_code
            == 401
        )


def test_bootstrap_cli_and_migration_0010_to_0011(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "upgrade_0010_to_0011.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("AEGIS_BOOTSTRAP_PASSWORD", "BootstrapOwnerSecret!9")
    get_settings.cache_clear()

    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    # Upgrade to 0010, insert pre-M7 anonymous ConsoleSession, then upgrade to 0011
    command.upgrade(alembic_cfg, "0010_console_auth_state")
    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO console_sessions (session_id_hash, expires_at, created_at) "
                    "VALUES (:h, :e, :c)"
                ),
                {
                    "h": "c" * 64,
                    "e": datetime.now(UTC) + timedelta(hours=1),
                    "c": datetime.now(UTC),
                },
            )
    finally:
        engine.dispose()

    command.upgrade(alembic_cfg, "0011_identity_org_foundation")

    # Verify pre-M7 anonymous sessions were invalidated and legacy org created
    engine = create_engine(db_url)
    try:
        SessionLocal = sessionmaker(bind=engine)
        with SessionLocal() as db:
            assert db.scalars(select(ConsoleSession)).all() == []
            legacy = db.scalar(select(Organization).where(Organization.slug == "legacy-default"))
            assert legacy is not None
            assert legacy.is_legacy is True
    finally:
        engine.dispose()

    # Upgrade remaining migrations so SecurityAuditLog exists before bootstrap_main
    command.upgrade(alembic_cfg, "head")

    # Bootstrap CLI succeeds once and rejects repeated bootstrap
    rc1 = bootstrap_main([
        "--org-name",
        "Primary Org",
        "--org-slug",
        "primary-org",
        "--email",
        "owner@primary.example",
        "--full-name",
        "Primary Owner",
    ])
    assert rc1 == 0

    rc2 = bootstrap_main([
        "--org-name",
        "Second Org",
        "--org-slug",
        "second-org",
        "--email",
        "owner2@primary.example",
        "--full-name",
        "Second Owner",
    ])
    assert rc2 == 1
