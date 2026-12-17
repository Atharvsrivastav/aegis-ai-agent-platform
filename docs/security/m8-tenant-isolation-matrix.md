# AEGIS M8 — Multi-Tenant Resource Isolation Matrix

**Audited Baseline:** `1cf800a342ba6d64d38903dd4adcf8897db8f91d` (`main`)

---

## 1. Domain & Identity Resource Isolation Matrix

| Resource / Table | Ownership Model | Unique Constraints | Service / Query Scoping | Worker Verification | Cross-Tenant Response |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `organizations` | Root tenant (`id`, `is_legacy`) | `slug` (unique) | `require_active_organization` rejects `is_legacy=True` & `status != 'active'` | `_verify_active_organization` fails closed | `403` |
| `organization_memberships` | `organization_id` FK (`RESTRICT`) | `(organization_id, user_id)` | Scoped by `org_ctx.organization_id` in `organization_service.py` | N/A | `404` |
| `agent_definitions` | `organization_id` FK (`RESTRICT`) | `(organization_id, name)` | `WHERE id = :id AND organization_id = :org_id` | Verified in `handle_agent_execution` & `handle_evaluation_execution` | `404` |
| `agent_runs` | `organization_id` FK (`RESTRICT`) | PK `id` | Scoped by `organization_id`; agent ownership verified | Created with `job.organization_id` | `404` |
| `execution_traces` | `organization_id` FK (`RESTRICT`) | `trace_id`, `run_id` | Scoped by `organization_id` in `observability_service.py` | Scoped in `handle_agent_execution` | `404` |
| `execution_spans` | Inherited via `trace_id` -> `execution_traces.organization_id` | PK `id` | Loaded via scoped `ExecutionTrace` | Written via scoped `ExecutionTracer` | `404` |
| `tool_policies` | `organization_id` FK (`RESTRICT`) | `(agent_id, tool_name)` | Scoped by `organization_id` + agent org verified | Enforced by `ToolGuard` with `organization_id` | `404` |
| `tool_audit_logs` | `organization_id` FK (`RESTRICT`) | PK `id` | Scoped by `organization_id` in `tool_service.py` | Written with `organization_id` | Empty list / `404` |
| `evaluation_datasets` | `organization_id` FK (`RESTRICT`) | `(organization_id, name, version)` | Scoped by `organization_id` in `evaluation_service.py` | Verified in `handle_evaluation_execution` | `404` |
| `evaluation_cases` | Inherited via `dataset_id` -> `evaluation_datasets.organization_id` | `(dataset_id, case_key)` | Parent dataset ownership checked before case read/mutate | Loaded from verified dataset | `404` |
| `evaluation_runs` | `organization_id` FK (`RESTRICT`) | PK `id` | Scoped by `organization_id`; dataset + agent org verified | Verified on resumption in `handle_evaluation_execution` | `404` |
| `evaluation_results` | Inherited via `evaluation_run_id` -> `evaluation_runs.organization_id` | `(evaluation_run_id, case_id)` | Loaded via scoped `EvaluationRun` | Persisted under verified `EvaluationRun` | `404` |
| `execution_jobs` | `organization_id` FK (`RESTRICT`) | `(organization_id, idempotency_key)` | Scoped by `organization_id` in `queue.py` & `cancellation.py` | Claimed with `Organization` `FOR UPDATE`; `job.organization_id` authoritative | `404` |
| `model_pricings` | Global reference table (`provider`, `model`, `pricing_version`) | `(provider, model, pricing_version)` | Read-only pricing lookup | Read-only | N/A (shared pricing catalog) |
| `worker_heartbeats` | Global fleet liveness (`worker_id`) | PK `worker_id` | Read-only operational fleet view | Upserted by `DurableWorker` | N/A (infrastructure) |
| `console_sessions` | `user_id` + `active_organization_id` | PK `session_id_hash` | Resolved exclusively from cookie/token hash | N/A | `401` / `403` |

---

## 2. Frontend & Session Isolation Guarantees

- **No Client-Supplied Organization Context:** `aegisFetch` (`frontend/src/lib/api/client.ts`) derives `X-Session-Hash` exclusively from the `HttpOnly` signed cookie.
- **Stale-Free Organization Switching:** `ConsoleShell.handleOrganizationChange` awaits `POST /api/auth/switch-organization` and executes `window.location.assign(pathname)` with `<main key={session.active_organization_id}>`, discarding all client-side React state from the previous organization.
