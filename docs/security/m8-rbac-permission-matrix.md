# AEGIS M8 — RBAC Permission Matrix

**Audited Baseline:** `1cf800a342ba6d64d38903dd4adcf8897db8f91d` (`main`)  
**Authoritative Backend Source:** `backend/app/auth/permissions.py:6-70` (`Permission`, `ROLE_PERMISSIONS`)  
**Frontend UX Mirror:** `frontend/src/lib/auth/permissions.ts:1-34` (`AEGIS_PERMISSIONS`, `hasPermission`)

---

## 1. Role-to-Permission Matrix

| Permission | Viewer | Developer | Admin | Owner | Enforcement Layer |
| :--- | :---: | :---: | :---: | :---: | :--- |
| `agents:read` | Yes | Yes | Yes | Yes | `GET /api/v1/agents*`, `ConsoleShell` |
| `agents:write` | No | Yes | Yes | Yes | `POST /api/v1/agents`, `PATCH /api/v1/agents/{id}` |
| `agents:execute` | No | Yes | Yes | Yes | `POST /api/v1/agents/runs` |
| `observability:read` | Yes | Yes | Yes | Yes | `GET /api/v1/observability/{overview,runs,traces,agents/*/metrics,health}` |
| `costs:read` | Yes | Yes | Yes | Yes | `GET /api/v1/observability/costs` |
| `tools:read` | Yes | Yes | Yes | Yes | `GET /api/v1/tools*`, `GET /api/v1/agents/{id}/tool-policies` |
| `tools:manage` | No | No | Yes | Yes | `PUT/DELETE /api/v1/agents/{id}/tool-policies/{tool_name}` |
| `evaluations:read` | Yes | Yes | Yes | Yes | `GET /api/v1/evaluations/*` |
| `evaluations:write` | No | Yes | Yes | Yes | `POST/PATCH/DELETE /api/v1/evaluations/datasets*`, `POST /runs*` |
| `jobs:read` | Yes | Yes | Yes | Yes | `GET /api/v1/jobs*` |
| `jobs:manage` | No | Yes | Yes | Yes | `POST /api/v1/jobs`, `POST /api/v1/jobs/{id}/{cancel,retry}` |
| `members:manage` | No | No | Yes | Yes | `POST/PATCH/DELETE /api/v1/organizations/current/members*` |
| `org:admin` | No | No | No | Yes | `PATCH /api/v1/organizations/current`, assign/modify/remove `owner` *(proposed M8.1: `GET /api/v1/organizations/current/audit-logs`)* |

---

## 2. Multi-Layer Enforcement Verification

1. **Frontend Navigation & Actions (UX Only):** `ConsoleShell` filters `PRIMARY_NAV` by `session.permissions`; feature client components hide unauthorized buttons.
2. **Next.js BFF (`/api/console/**`):** Validates `Origin`/`Host` CSRF, `HttpOnly` cookie signature, `zod` schema, and forwards server-derived `X-Session-Hash` + `X-API-Key`.
3. **FastAPI Dependency (`require_permission`):** Verifies active session, active user, active non-legacy org, active membership, and `has_permission(role, permission)` (`401`/`403`).
4. **Service & Business Logic:** `organization_service.py` enforces `ORG_ADMIN` for `owner` role assignment/modification/removal (preventing `admin` -> `owner` vertical escalation) and `update_membership_role_or_status` enforces last-active-Owner protection (`409`).
5. **Database Queries:** All domain queries filter by `organization_id = org_ctx.organization_id` (`404` on foreign/missing IDs).
