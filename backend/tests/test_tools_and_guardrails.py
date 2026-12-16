"""Tests for Milestone 3 Tool Registry, Default-Deny Guardrails, and Audit Logs."""

import uuid

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.db.base import Base
from app.main import create_app
from app.telemetry.tracer import ExecutionTracer
from app.tools.builtins import SafeMathArgs, run_safe_math
from app.tools.guard import ToolGuard, ToolPermissionDeniedError
from tests.auth_helpers import authenticate_test_client


def _register_tool_agent(client: TestClient, name: str) -> str:
    resp = client.post(
        "/api/v1/agents",
        json={
            "name": name,
            "model_provider": "test",
            "model_name": "test-model-v1",
            "system_prompt": "Use tools only when permitted.",
            "configuration": {"test_behavior": "tool_call"},
        },
    )
    assert resp.status_code == 201
    return str(resp.json()["id"])


def test_tool_endpoints_require_api_key(test_settings: Settings) -> None:
    """All tool registry, policy, and audit endpoints must fail closed with 401."""
    app = create_app(test_settings)
    with TestClient(app) as unauth:
        Base.metadata.create_all(bind=app.state.engine)
        aid = str(uuid.uuid4())
        assert unauth.get("/api/v1/tools").status_code == 401
        assert unauth.get("/api/v1/tools/audit-logs").status_code == 401
        assert unauth.get(f"/api/v1/agents/{aid}/tool-policies").status_code == 401
        assert (
            unauth.put(
                f"/api/v1/agents/{aid}/tool-policies/echo",
                json={"effect": "allow"},
            ).status_code
            == 401
        )
        assert (
            unauth.delete(f"/api/v1/agents/{aid}/tool-policies/echo").status_code
            == 401
        )


def test_list_registered_tools_and_policy_crud(client: TestClient) -> None:
    """Verify built-in tool listing and agent ToolPolicy CRUD."""
    tools_resp = client.get("/api/v1/tools")
    assert tools_resp.status_code == 200
    names = {item["name"] for item in tools_resp.json()["items"]}
    assert names == {"echo", "safe_math", "text_stats", "utc_now"}

    agent_id = _register_tool_agent(client, "policy-crud-agent")

    bad_tool = client.put(
        f"/api/v1/agents/{agent_id}/tool-policies/nonexistent_tool",
        json={"effect": "allow"},
    )
    assert bad_tool.status_code == 404

    put_resp = client.put(
        f"/api/v1/agents/{agent_id}/tool-policies/echo",
        json={
            "effect": "allow",
            "max_calls_per_run": 3,
            "argument_constraints": {
                "max_arg_bytes": 512,
                "blocked_substrings": ["secret"],
            },
        },
    )
    assert put_resp.status_code == 200
    assert put_resp.json()["effect"] == "allow"
    assert put_resp.json()["max_calls_per_run"] == 3

    list_resp = client.get(f"/api/v1/agents/{agent_id}/tool-policies")
    assert list_resp.status_code == 200
    assert list_resp.json()["total"] == 1

    del_resp = client.delete(f"/api/v1/agents/{agent_id}/tool-policies/echo")
    assert del_resp.status_code == 204
    assert client.get(f"/api/v1/agents/{agent_id}/tool-policies").json()["total"] == 0


def test_default_deny_blocks_unpermitted_tool_and_audits(client: TestClient) -> None:
    """Without an allow policy, tool execution must be denied and audited."""
    agent_id = _register_tool_agent(client, "default-deny-agent")

    run_resp = client.post(
        "/api/v1/agents/runs",
        json={
            "agent_id": agent_id,
            "input": {
                "prompt": "Try calling echo",
                "context": {"tool_name": "echo", "tool_args": {"message": "hi"}},
            },
        },
    )
    assert run_resp.status_code == 201
    run = run_resp.json()
    assert run["status"] == "failed"
    assert run["error"]["category"] == "tool_permission_denied"

    audits = client.get(
        f"/api/v1/tools/audit-logs?agent_id={agent_id}&decision=denied"
    ).json()
    assert audits["total"] == 1
    entry = audits["items"][0]
    assert entry["tool_name"] == "echo"
    assert entry["execution_status"] == "blocked"
    assert entry["run_id"] == run["id"]


def test_allowed_tool_executes_creates_span_and_audits(client: TestClient) -> None:
    """An active allow policy permits safe tool execution with span & audit log."""
    agent_id = _register_tool_agent(client, "allow-math-agent")
    client.put(
        f"/api/v1/agents/{agent_id}/tool-policies/safe_math",
        json={"effect": "allow", "max_calls_per_run": 2},
    )

    run_resp = client.post(
        "/api/v1/agents/runs",
        json={
            "agent_id": agent_id,
            "input": {
                "prompt": "Compute 2 + 3 * 4",
                "context": {
                    "tool_name": "safe_math",
                    "tool_args": {"expression": "2 + 3 * 4"},
                },
            },
        },
    )
    assert run_resp.status_code == 201
    run = run_resp.json()
    assert run["status"] == "completed"
    assert "14.0" in run["output"]["answer"]

    trace = client.get(f"/api/v1/observability/runs/{run['id']}").json()
    span_ops = [s["operation_name"] for s in trace["spans"]]
    assert "tool_invocation:safe_math" in span_ops

    audits = client.get(f"/api/v1/tools/audit-logs?run_id={run['id']}").json()
    assert audits["total"] == 1
    assert audits["items"][0]["decision"] == "allowed"
    assert audits["items"][0]["execution_status"] == "succeeded"


def test_blocked_substring_and_explicit_deny_and_schema_validation(
    client: TestClient,
) -> None:
    """Argument constraints, explicit deny, and schema validation must block & audit."""
    agent_id = _register_tool_agent(client, "constrained-agent")
    client.put(
        f"/api/v1/agents/{agent_id}/tool-policies/echo",
        json={
            "effect": "allow",
            "argument_constraints": {
                "max_arg_bytes": 128,
                "blocked_substrings": ["forbidden_token"],
            },
        },
    )

    blocked_run = client.post(
        "/api/v1/agents/runs",
        json={
            "agent_id": agent_id,
            "input": {
                "prompt": "Echo blocked",
                "context": {
                    "tool_name": "echo",
                    "tool_args": {"message": "contains FORBIDDEN_TOKEN inside"},
                },
            },
        },
    ).json()
    assert blocked_run["status"] == "failed"
    assert blocked_run["error"]["category"] == "tool_permission_denied"

    audits = client.get(
        f"/api/v1/tools/audit-logs?run_id={blocked_run['id']}"
    ).json()
    assert audits["total"] == 1
    assert "FORBIDDEN_TOKEN" not in str(audits["items"][0]["arguments_summary"])
    assert audits["items"][0]["arguments_summary"]["keys"] == ["message"]

    # Explicit deny overrides
    client.put(
        f"/api/v1/agents/{agent_id}/tool-policies/echo",
        json={"effect": "deny"},
    )
    denied_run = client.post(
        "/api/v1/agents/runs",
        json={
            "agent_id": agent_id,
            "input": {
                "prompt": "Echo denied",
                "context": {"tool_name": "echo", "tool_args": {"message": "clean"}},
            },
        },
    ).json()
    assert denied_run["status"] == "failed"
    assert denied_run["error"]["category"] == "tool_permission_denied"


def test_safe_math_rejects_arbitrary_code() -> None:
    """safe_math must reject function calls, attribute access, and division by zero."""
    with pytest.raises(ValueError):
        run_safe_math(SafeMathArgs(expression="__import__('os').system('ls')"))
    with pytest.raises(ValueError):
        run_safe_math(SafeMathArgs(expression="1 / 0"))
    assert run_safe_math(SafeMathArgs(expression="(10 - 2) / 4"))["result"] == 2.0


def test_tool_guard_call_limit_and_invalid_schema(test_settings: Settings) -> None:
    """ToolGuard enforces max_calls_per_run and Pydantic argument schema validation."""
    app = create_app(test_settings)
    with TestClient(app) as client:
        Base.metadata.create_all(bind=app.state.engine)
        org_id = authenticate_test_client(client, api_key="test-aegis-api-key")
        agent_id = _register_tool_agent(client, "guard-unit-agent")
        client.put(
            f"/api/v1/agents/{agent_id}/tool-policies/echo",
            json={"effect": "allow", "max_calls_per_run": 1},
        )
        run = client.post(
            "/api/v1/agents/runs",
            json={"agent_id": agent_id, "input": {"prompt": "seed run"}},
        ).json()

        sf = app.state.session_factory
        with sf() as db:
            guard = ToolGuard(
                db=db,
                organization_id=org_id,
                agent_id=uuid.UUID(agent_id),
                run_id=uuid.UUID(run["id"]),
                tracer=ExecutionTracer(),
            )
            assert guard.invoke("echo", {"message": "first"}) == {"echo": "first"}
            with pytest.raises(ToolPermissionDeniedError, match="limit"):
                guard.invoke("echo", {"message": "second"})
            with pytest.raises(ToolPermissionDeniedError, match="not registered"):
                guard.invoke("shell_exec", {"cmd": "whoami"})
            db.commit()
