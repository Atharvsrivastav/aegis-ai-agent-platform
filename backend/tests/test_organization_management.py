"""M7.4 Backend Organization & Member Management Authorization Tests."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def _register_and_login(
    client: TestClient,
    *,
    email: str,
    password: str = "OrgTestPass!123",
    full_name: str = "User",
    organization_name: str = "Org",
) -> dict[str, str]:
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": password,
            "full_name": full_name,
            "organization_name": organization_name,
        },
    )
    assert reg.status_code == 201, reg.text
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    return {
        "X-API-Key": client.headers["X-API-Key"],
        "X-Session-Token": login.json()["session_token"],
    }


def test_organization_overview_rename_and_member_rbac_lifecycle(
    test_settings: Settings,
) -> None:
    """Verify org overview, owner-only rename, member CRUD, escalation blocks, and 404 parity."""
    app = create_app(test_settings)
    with TestClient(app) as client:
        from app.db.base import Base

        Base.metadata.create_all(bind=app.state.engine)
        assert test_settings.api_key is not None
        client.headers.update({"X-API-Key": test_settings.api_key.get_secret_value()})

        owner_a_hdrs = _register_and_login(
            client,
            email="owner-a@alpha.test",
            full_name="Owner Alpha",
            organization_name="Alpha Corp",
        )
        admin_hdrs = _register_and_login(
            client,
            email="admin-user@other.test",
            full_name="Admin User",
            organization_name="Admin Personal",
        )
        dev_hdrs = _register_and_login(
            client,
            email="dev-user@other.test",
            full_name="Dev User",
            organization_name="Dev Personal",
        )
        viewer_hdrs = _register_and_login(
            client,
            email="viewer-user@other.test",
            full_name="Viewer User",
            organization_name="Viewer Personal",
        )

        # 1. Owner views Alpha Corp overview
        ov = client.get("/api/v1/organizations/current", headers=owner_a_hdrs)
        assert ov.status_code == 200
        alpha_id = ov.json()["id"]
        assert ov.json()["name"] == "Alpha Corp"
        assert ov.json()["member_count"] == 1
        assert ov.json()["current_user_role"] == "owner"

        # 2. Owner adds admin, dev, viewer to Alpha Corp
        add_admin = client.post(
            "/api/v1/organizations/current/members",
            headers=owner_a_hdrs,
            json={"email": "admin-user@other.test", "role": "admin"},
        )
        assert add_admin.status_code == 201
        admin_mem_id = add_admin.json()["id"]

        add_dev = client.post(
            "/api/v1/organizations/current/members",
            headers=owner_a_hdrs,
            json={"email": "dev-user@other.test", "role": "developer"},
        )
        assert add_dev.status_code == 201
        dev_mem_id = add_dev.json()["id"]

        add_viewer = client.post(
            "/api/v1/organizations/current/members",
            headers=owner_a_hdrs,
            json={"email": "viewer-user@other.test", "role": "viewer"},
        )
        assert add_viewer.status_code == 201
        viewer_mem_id = add_viewer.json()["id"]

        # Duplicate add -> 409; unknown email -> 404
        assert (
            client.post(
                "/api/v1/organizations/current/members",
                headers=owner_a_hdrs,
                json={"email": "dev-user@other.test", "role": "viewer"},
            ).status_code
            == 409
        )
        assert (
            client.post(
                "/api/v1/organizations/current/members",
                headers=owner_a_hdrs,
                json={"email": "nobody@unknown.test", "role": "viewer"},
            ).status_code
            == 404
        )

        # Switch admin, dev, viewer into Alpha Corp
        for h in (admin_hdrs, dev_hdrs, viewer_hdrs):
            sw = client.post(
                "/api/v1/auth/switch-organization",
                headers=h,
                json={"organization_id": alpha_id},
            )
            assert sw.status_code == 200

        # 3. Only Owner can rename org; Admin/Dev/Viewer get 403
        assert (
            client.patch(
                "/api/v1/organizations/current",
                headers=admin_hdrs,
                json={"name": "Hijacked"},
            ).status_code
            == 403
        )
        renamed = client.patch(
            "/api/v1/organizations/current",
            headers=owner_a_hdrs,
            json={"name": "Alpha Corp Renamed"},
        )
        assert renamed.status_code == 200
        assert renamed.json()["name"] == "Alpha Corp Renamed"
        assert renamed.json()["member_count"] == 4

        # 4. Developer and Viewer cannot add/update/remove members (403)
        for low_h in (dev_hdrs, viewer_hdrs):
            assert (
                client.post(
                    "/api/v1/organizations/current/members",
                    headers=low_h,
                    json={"email": "nobody@unknown.test", "role": "viewer"},
                ).status_code
                == 403
            )
            assert (
                client.patch(
                    f"/api/v1/organizations/current/members/{viewer_mem_id}",
                    headers=low_h,
                    json={"role": "developer"},
                ).status_code
                == 403
            )
            assert (
                client.delete(
                    f"/api/v1/organizations/current/members/{viewer_mem_id}",
                    headers=low_h,
                ).status_code
                == 403
            )

        # 5. Admin cannot escalate self or others to owner, nor modify/remove owner
        members_list = client.get(
            "/api/v1/organizations/current/members", headers=owner_a_hdrs
        ).json()["items"]
        owner_mem_id = next(m["id"] for m in members_list if m["role"] == "owner")

        assert (
            client.patch(
                f"/api/v1/organizations/current/members/{admin_mem_id}",
                headers=admin_hdrs,
                json={"role": "owner"},
            ).status_code
            == 403
        )
        assert (
            client.patch(
                f"/api/v1/organizations/current/members/{owner_mem_id}",
                headers=admin_hdrs,
                json={"role": "viewer"},
            ).status_code
            == 403
        )
        assert (
            client.delete(
                f"/api/v1/organizations/current/members/{owner_mem_id}",
                headers=admin_hdrs,
            ).status_code
            == 403
        )

        # Admin CAN promote viewer -> developer
        promo = client.patch(
            f"/api/v1/organizations/current/members/{viewer_mem_id}",
            headers=admin_hdrs,
            json={"role": "developer"},
        )
        assert promo.status_code == 200
        assert promo.json()["role"] == "developer"

        # 6. Last-owner protection (409)
        assert (
            client.patch(
                f"/api/v1/organizations/current/members/{owner_mem_id}",
                headers=owner_a_hdrs,
                json={"role": "admin"},
            ).status_code
            == 409
        )
        assert (
            client.delete(
                f"/api/v1/organizations/current/members/{owner_mem_id}",
                headers=owner_a_hdrs,
            ).status_code
            == 409
        )

        # 7. Cross-org membership ID returns 404 (no existence leak)
        outsider_hdrs = _register_and_login(
            client,
            email="outsider@beta.test",
            full_name="Outsider",
            organization_name="Beta Corp",
        )
        foreign_patch = client.patch(
            f"/api/v1/organizations/current/members/{dev_mem_id}",
            headers=outsider_hdrs,
            json={"role": "viewer"},
        )
        missing_patch = client.patch(
            f"/api/v1/organizations/current/members/{uuid.uuid4()}",
            headers=outsider_hdrs,
            json={"role": "viewer"},
        )
        assert foreign_patch.status_code == 404
        assert missing_patch.status_code == 404

        # 8. Remove dev from Alpha Corp -> dev can no longer switch to Alpha Corp
        del_dev = client.delete(
            f"/api/v1/organizations/current/members/{dev_mem_id}",
            headers=admin_hdrs,
        )
        assert del_dev.status_code == 204
        assert (
            client.post(
                "/api/v1/auth/switch-organization",
                headers=dev_hdrs,
                json={"organization_id": alpha_id},
            ).status_code
            == 403
        )
