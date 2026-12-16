"""M7.2 Two-Organization Tenant Isolation & RBAC Security Test Suite."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.passwords import hash_password
from app.auth.permissions import Permission, has_permission
from app.core.config import Settings
from app.db.base import Base
from app.main import create_app
from app.models.console_auth import ConsoleSession
from app.models.evaluation import EvaluationRun
from app.models.identity import Organization, OrganizationMembership, User
from app.orchestration.models import ExecutionJob
from app.orchestration.queue import claim_next_jobs, fail_or_retry_job
from app.orchestration.retry import RetryPolicy


@dataclass
class _Actor:
    user_id: uuid.UUID
    org_id: uuid.UUID
    email: str
    role: str
    session_hash: str
    headers: dict[str, str]


@dataclass
class _TwoOrgWorld:
    org_a_id: uuid.UUID
    org_b_id: uuid.UUID
    org_a_owner: _Actor
    org_a_dev: _Actor
    org_a_viewer: _Actor
    org_b_owner: _Actor
    org_b_dev: _Actor


def _create_user_with_session(
    db: Session,
    *,
    api_key: str,
    email: str,
    org_id: uuid.UUID,
    role: str,
    membership_status: str = "active",
    user_status: str = "active",
) -> _Actor:
    user = User(
        email=email.lower(),
        password_hash=hash_password("StrongPassword!123"),
        full_name=email.split("@")[0],
        status=user_status,
    )
    db.add(user)
    db.flush()
    db.add(
        OrganizationMembership(
            organization_id=org_id,
            user_id=user.id,
            role=role,
            status=membership_status,
        )
    )
    raw_token = f"raw-session-{uuid.uuid4()}"
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    now = datetime.now(UTC)
    db.add(
        ConsoleSession(
            session_id_hash=token_hash,
            user_id=user.id,
            active_organization_id=org_id,
            expires_at=now + timedelta(hours=8),
        )
    )
    db.commit()
    return _Actor(
        user_id=user.id,
        org_id=org_id,
        email=email,
        role=role,
        session_hash=token_hash,
        headers={"X-API-Key": api_key, "X-Session-Token": raw_token},
    )


@pytest.fixture()
def two_org_env(test_settings: Settings) -> Iterator[tuple[TestClient, _TwoOrgWorld]]:
    """Create a fresh app and two isolated organizations with multi-role actors."""
    app = create_app(test_settings)
    with TestClient(app) as client:
        Base.metadata.create_all(bind=cast(Any, app).state.engine)
        sf = cast(Any, app).state.session_factory
        assert test_settings.api_key is not None
        api_key = test_settings.api_key.get_secret_value()
        with sf() as db:
            org_a = Organization(name="Org Alpha", slug="org-alpha", status="active")
            org_b = Organization(name="Org Beta", slug="org-beta", status="active")
            db.add_all([org_a, org_b])
            db.flush()
            org_a_id = org_a.id
            org_b_id = org_b.id

            a_owner = _create_user_with_session(
                db, api_key=api_key, email="a-owner@alpha.test", org_id=org_a_id, role="owner"
            )
            a_dev = _create_user_with_session(
                db, api_key=api_key, email="a-dev@alpha.test", org_id=org_a_id, role="developer"
            )
            a_viewer = _create_user_with_session(
                db, api_key=api_key, email="a-viewer@alpha.test", org_id=org_a_id, role="viewer"
            )
            b_owner = _create_user_with_session(
                db, api_key=api_key, email="b-owner@beta.test", org_id=org_b_id, role="owner"
            )
            b_dev = _create_user_with_session(
                db, api_key=api_key, email="b-dev@beta.test", org_id=org_b_id, role="developer"
            )

        yield client, _TwoOrgWorld(
            org_a_id=org_a_id,
            org_b_id=org_b_id,
            org_a_owner=a_owner,
            org_a_dev=a_dev,
            org_a_viewer=a_viewer,
            org_b_owner=b_owner,
            org_b_dev=b_dev,
        )


def _setup_org_a_resources(client: TestClient, headers: dict[str, str]) -> dict[str, str]:
    """Create an agent, run, tool policy/audit, dataset/case/eval-run, and job in Org A."""
    agent_resp = client.post(
        "/api/v1/agents",
        headers=headers,
        json={
            "name": "shared-agent-name",
            "model_provider": "test",
            "model_name": "test-model-v1",
            "system_prompt": "Be helpful.",
        },
    )
    assert agent_resp.status_code == 201, agent_resp.text
    agent_id = agent_resp.json()["id"]

    # Put tool policy allowing echo
    policy_resp = client.put(
        f"/api/v1/agents/{agent_id}/tool-policies/echo",
        headers=headers,
        json={
            "effect": "allow",
            "is_active": True,
            "max_calls_per_run": 3,
            "argument_constraints": {},
        },
    )
    assert policy_resp.status_code == 200, policy_resp.text

    # Execute agent run with echo tool so audit log + trace are created
    run_resp = client.post(
        "/api/v1/agents/runs",
        headers=headers,
        json={
            "agent_id": agent_id,
            "input": {
                "prompt": "Run echo tool",
                "context": {"tool_name": "echo", "tool_args": {"message": "alpha"}},
            },
        },
    )
    assert run_resp.status_code == 201, run_resp.text
    run_id = run_resp.json()["id"]

    obs_run_resp = client.get(f"/api/v1/observability/runs/{run_id}", headers=headers)
    assert obs_run_resp.status_code == 200, obs_run_resp.text
    trace_id = obs_run_resp.json()["trace_id"]

    # Dataset + Case + EvaluationRun
    ds_resp = client.post(
        "/api/v1/evaluations/datasets",
        headers=headers,
        json={"name": "shared-dataset-name"},
    )
    assert ds_resp.status_code == 201, ds_resp.text
    dataset_id = ds_resp.json()["id"]

    case_resp = client.post(
        f"/api/v1/evaluations/datasets/{dataset_id}/cases",
        headers=headers,
        json={"case_key": "c1", "input_prompt": "Hello Org A"},
    )
    assert case_resp.status_code == 201, case_resp.text

    eval_resp = client.post(
        "/api/v1/evaluations/runs",
        headers=headers,
        json={"dataset_id": dataset_id, "agent_id": agent_id},
    )
    assert eval_resp.status_code == 201, eval_resp.text
    eval_run_id = eval_resp.json()["id"]

    # Job
    job_resp = client.post(
        "/api/v1/jobs",
        headers=headers,
        json={
            "job_type": "agent_execution",
            "payload": {"agent_id": agent_id, "prompt": "queued job"},
            "idempotency_key": "shared-idem-key-1",
        },
    )
    assert job_resp.status_code == 202, job_resp.text
    job_id = job_resp.json()["job_id"]

    return {
        "agent_id": agent_id,
        "run_id": run_id,
        "trace_id": trace_id,
        "dataset_id": dataset_id,
        "eval_run_id": eval_run_id,
        "job_id": job_id,
    }


def test_cross_tenant_read_write_execute_and_404_parity(
    two_org_env: tuple[TestClient, _TwoOrgWorld],
) -> None:
    """Verify Org B cannot read, mutate, execute, cancel, or retry Org A resources."""
    client, world = two_org_env
    res = _setup_org_a_resources(client, world.org_a_owner.headers)
    b_hdrs = world.org_b_owner.headers
    missing_uuid = str(uuid.uuid4())
    missing_trace = "0" * 32

    # 1. Cross-tenant agent read & 404 parity
    r_foreign = client.get(f"/api/v1/agents/{res['agent_id']}", headers=b_hdrs)
    r_missing = client.get(f"/api/v1/agents/{missing_uuid}", headers=b_hdrs)
    assert r_foreign.status_code == 404
    assert r_missing.status_code == 404
    assert r_foreign.json()["detail"].replace(res["agent_id"], "<ID>") == r_missing.json()[
        "detail"
    ].replace(missing_uuid, "<ID>")

    # 2. Cross-tenant agent update & 404 parity
    u_foreign = client.patch(
        f"/api/v1/agents/{res['agent_id']}",
        headers=b_hdrs,
        json={"description": "hijack"},
    )
    u_missing = client.patch(
        f"/api/v1/agents/{missing_uuid}",
        headers=b_hdrs,
        json={"description": "hijack"},
    )
    assert u_foreign.status_code == 404
    assert u_missing.status_code == 404
    assert u_foreign.json()["detail"].replace(res["agent_id"], "<ID>") == u_missing.json()[
        "detail"
    ].replace(missing_uuid, "<ID>")

    # 3. Cross-tenant agent execute & 404 parity
    e_foreign = client.post(
        "/api/v1/agents/runs",
        headers=b_hdrs,
        json={"agent_id": res["agent_id"], "input": {"prompt": "pwn"}},
    )
    e_missing = client.post(
        "/api/v1/agents/runs",
        headers=b_hdrs,
        json={"agent_id": missing_uuid, "input": {"prompt": "pwn"}},
    )
    assert e_foreign.status_code == 404
    assert e_missing.status_code == 404
    assert e_foreign.json()["detail"].replace(res["agent_id"], "<ID>") == e_missing.json()[
        "detail"
    ].replace(missing_uuid, "<ID>")

    # 4. Cross-tenant run detail & agent runs list
    assert client.get(f"/api/v1/agents/runs/{res['run_id']}", headers=b_hdrs).status_code == 404
    assert client.get(f"/api/v1/agents/{res['agent_id']}/runs", headers=b_hdrs).status_code == 404
    assert client.get("/api/v1/agents", headers=b_hdrs).json()["items"] == []

    # 5. Cross-tenant trace & observability run detail
    t_foreign = client.get(f"/api/v1/observability/traces/{res['trace_id']}", headers=b_hdrs)
    t_missing = client.get(f"/api/v1/observability/traces/{missing_trace}", headers=b_hdrs)
    assert t_foreign.status_code == 404
    assert t_missing.status_code == 404
    assert t_foreign.json()["detail"].replace(res["trace_id"], "<ID>") == t_missing.json()[
        "detail"
    ].replace(missing_trace, "<ID>")
    assert (
        client.get(f"/api/v1/observability/runs/{res['run_id']}", headers=b_hdrs).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/observability/agents/{res['agent_id']}/metrics", headers=b_hdrs
        ).status_code
        == 404
    )

    # 6 & 7. Observability aggregation & cost visibility are scoped to caller's org
    overview_b = client.get("/api/v1/observability/overview", headers=b_hdrs)
    assert overview_b.status_code == 200
    assert overview_b.json()["total_executions"] == 0
    assert overview_b.json()["costs_by_currency"] == []
    assert client.get("/api/v1/observability/runs", headers=b_hdrs).json()["items"] == []
    costs_b = client.get("/api/v1/observability/costs", headers=b_hdrs)
    assert costs_b.status_code == 200
    assert costs_b.json()["totals_by_currency"] == []

    # 8 & 9. Tool policy read & mutation & 10. Audit log access
    assert (
        client.get(f"/api/v1/agents/{res['agent_id']}/tool-policies", headers=b_hdrs).status_code
        == 404
    )
    assert (
        client.put(
            f"/api/v1/agents/{res['agent_id']}/tool-policies/echo",
            headers=b_hdrs,
            json={"effect": "allow", "is_active": True, "max_calls_per_run": 1},
        ).status_code
        == 404
    )
    assert (
        client.delete(
            f"/api/v1/agents/{res['agent_id']}/tool-policies/echo", headers=b_hdrs
        ).status_code
        == 404
    )
    audit_b = client.get("/api/v1/tools/audit-logs", headers=b_hdrs)
    assert audit_b.status_code == 200
    assert audit_b.json()["items"] == []

    # 11. Cross-tenant dataset & cases read
    assert (
        client.get(f"/api/v1/evaluations/datasets/{res['dataset_id']}", headers=b_hdrs).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/evaluations/datasets/{res['dataset_id']}/cases", headers=b_hdrs
        ).status_code
        == 404
    )
    assert client.get("/api/v1/evaluations/datasets", headers=b_hdrs).json()["items"] == []

    # 12. Cross-tenant evaluation creation (foreign dataset OR foreign agent) & results
    b_agent = client.post(
        "/api/v1/agents",
        headers=b_hdrs,
        json={
            "name": "beta-only-agent",
            "model_provider": "test",
            "model_name": "test-model-v1",
            "system_prompt": "Beta",
        },
    ).json()["id"]
    b_ds = client.post(
        "/api/v1/evaluations/datasets",
        headers=b_hdrs,
        json={"name": "beta-only-ds"},
    ).json()["id"]
    assert (
        client.post(
            "/api/v1/evaluations/runs",
            headers=b_hdrs,
            json={"dataset_id": res["dataset_id"], "agent_id": b_agent},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/evaluations/runs",
            headers=b_hdrs,
            json={"dataset_id": b_ds, "agent_id": res["agent_id"]},
        ).status_code
        == 404
    )
    assert (
        client.get(f"/api/v1/evaluations/runs/{res['eval_run_id']}", headers=b_hdrs).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/evaluations/runs/{res['eval_run_id']}/results", headers=b_hdrs
        ).status_code
        == 404
    )
    assert client.get("/api/v1/evaluations/runs", headers=b_hdrs).json()["items"] == []

    # 13, 14, 15. Cross-tenant job read, cancel, retry
    j_foreign = client.get(f"/api/v1/jobs/{res['job_id']}", headers=b_hdrs)
    j_missing = client.get(f"/api/v1/jobs/{missing_uuid}", headers=b_hdrs)
    assert j_foreign.status_code == 404
    assert j_missing.status_code == 404
    assert j_foreign.json()["detail"].replace(res["job_id"], "<ID>") == j_missing.json()[
        "detail"
    ].replace(missing_uuid, "<ID>")
    assert client.get("/api/v1/jobs", headers=b_hdrs).json()["items"] == []
    assert client.post(f"/api/v1/jobs/{res['job_id']}/cancel", headers=b_hdrs).status_code == 404

    # Move Org A job to dead_letter so retry works for Org A, then verify Org B gets 404
    sf = cast(Any, client.app).state.session_factory
    with sf() as db:
        claim_next_jobs(db, worker_id="w-dlq", limit=5)
        job_row = db.get(ExecutionJob, uuid.UUID(res["job_id"]))
        assert job_row is not None
        job_row.max_attempts = 1
        db.commit()
        fail_or_retry_job(
            db,
            job_id=job_row.id,
            worker_id="w-dlq",
            error_category="internal_error",
            error_message="boom",
            retry_policy=RetryPolicy(),
        )
    assert client.post(f"/api/v1/jobs/{res['job_id']}/retry", headers=b_hdrs).status_code == 404


def test_scoped_uniqueness_across_organizations(
    two_org_env: tuple[TestClient, _TwoOrgWorld],
) -> None:
    """Verify duplicate agent names, dataset name+version, and idempotency keys work across orgs."""
    client, world = two_org_env
    res_a = _setup_org_a_resources(client, world.org_a_owner.headers)

    # Org B creates same agent name, same dataset name+version, and same idempotency_key
    b_agent = client.post(
        "/api/v1/agents",
        headers=world.org_b_owner.headers,
        json={
            "name": "shared-agent-name",
            "model_provider": "test",
            "model_name": "test-model-v1",
            "system_prompt": "Org B agent.",
        },
    )
    assert b_agent.status_code == 201, b_agent.text
    assert b_agent.json()["id"] != res_a["agent_id"]

    b_ds = client.post(
        "/api/v1/evaluations/datasets",
        headers=world.org_b_owner.headers,
        json={"name": "shared-dataset-name"},
    )
    assert b_ds.status_code == 201, b_ds.text
    assert b_ds.json()["id"] != res_a["dataset_id"]
    assert b_ds.json()["version"] == 1

    b_job = client.post(
        "/api/v1/jobs",
        headers=world.org_b_owner.headers,
        json={
            "job_type": "agent_execution",
            "payload": {"agent_id": b_agent.json()["id"], "prompt": "beta job"},
            "idempotency_key": "shared-idem-key-1",
        },
    )
    assert b_job.status_code == 202, b_job.text
    assert b_job.json()["job_id"] != res_a["job_id"]


def test_rbac_permissions_and_inactive_suspended_legacy_rejection(
    two_org_env: tuple[TestClient, _TwoOrgWorld],
) -> None:
    """Verify Viewer/Developer RBAC, suspended membership/org, and legacy-default block."""
    client, world = two_org_env
    res_a = _setup_org_a_resources(client, world.org_a_owner.headers)

    # 19. Viewer can read, but is denied AGENTS_EXECUTE (and AGENTS_WRITE / TOOLS_MANAGE)
    assert client.get("/api/v1/agents", headers=world.org_a_viewer.headers).status_code == 200
    v_exec = client.post(
        "/api/v1/agents/runs",
        headers=world.org_a_viewer.headers,
        json={"agent_id": res_a["agent_id"], "input": {"prompt": "viewer run"}},
    )
    assert v_exec.status_code == 403
    v_create = client.post(
        "/api/v1/agents",
        headers=world.org_a_viewer.headers,
        json={
            "name": "viewer-agent",
            "model_provider": "test",
            "model_name": "test-model-v1",
            "system_prompt": "No",
        },
    )
    assert v_create.status_code == 403

    # 20. Developer cannot manage tools (TOOLS_MANAGE) and does not hold MEMBERS_MANAGE
    assert not has_permission("developer", Permission.MEMBERS_MANAGE)
    dev_tool_mut = client.put(
        f"/api/v1/agents/{res_a['agent_id']}/tool-policies/echo",
        headers=world.org_a_dev.headers,
        json={"effect": "allow", "is_active": True, "max_calls_per_run": 1},
    )
    assert dev_tool_mut.status_code == 403

    # 21. Inactive membership loses access immediately
    sf = cast(Any, client.app).state.session_factory
    with sf() as db:
        dev_mem = db.scalar(
            select(OrganizationMembership).where(
                OrganizationMembership.organization_id == world.org_a_id,
                OrganizationMembership.user_id == world.org_a_dev.user_id,
            )
        )
        assert dev_mem is not None
        dev_mem.status = "suspended"
        db.commit()
    assert client.get("/api/v1/agents", headers=world.org_a_dev.headers).status_code == 403

    # 22. Suspended organization loses access immediately
    with sf() as db:
        org_b = db.get(Organization, world.org_b_id)
        assert org_b is not None
        org_b.status = "suspended"
        db.commit()
    assert client.get("/api/v1/agents", headers=world.org_b_owner.headers).status_code == 403

    # 23. legacy-default organization is inaccessible to ordinary customer memberships
    with sf() as db:
        legacy_org = Organization(
            name="Legacy Default",
            slug="legacy-default",
            status="active",
            is_legacy=True,
        )
        db.add(legacy_org)
        db.flush()
        legacy_actor = _create_user_with_session(
            db,
            api_key=world.org_a_owner.headers["X-API-Key"],
            email="legacy-probe@example.com",
            org_id=legacy_org.id,
            role="owner",
        )
    assert client.get("/api/v1/agents", headers=legacy_actor.headers).status_code == 403

    # Also verify no EvaluationRun leaks across orgs via direct DB check
    with sf() as db:
        eval_runs_b = list(
            db.scalars(
                select(EvaluationRun).where(EvaluationRun.organization_id == world.org_b_id)
            ).all()
        )
        assert eval_runs_b == []
