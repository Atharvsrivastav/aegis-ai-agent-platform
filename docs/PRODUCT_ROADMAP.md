# AEGIS Product Roadmap

Complementing [development-roadmap.md](file:///c:/Users/Atharv/Desktop/AEGIS/docs/development-roadmap.md), this summary tracks the active delivery sequence from verified state:

| Milestone | Scope | Status |
|---|---|---|
| **M0 – M7.5** | Foundation, Agent Runtime, Observability/Cost, Tool Guardrails, Evaluation Suite + Hardening, Durable Orchestration + Budget Recovery, Enterprise Console, Multi-Tenant Identity/Isolation/Worker Fairness/Prod Readiness | **Completed & Merged** (`main`) |
| **M8 Phase 0** | Comprehensive Security Audit & Threat Model (`PR #17`) | **Completed & Merged** (`main`) |
| **M8.1** | PostgreSQL Atomic Rate Limiting (`0013`), Tenant-Scoped Security Audit Logging (`0014`), Dynamic `Retry-After` (`PR #18`) | **Completed & Merged** (`main`) |
| **M8.2A** | Canonical `workers` registry, `worker_principals`, `worker_organization_scopes`, `tenant_db_principals`, opaque SHA-256 `lease_token_hash`, `aegis_queue`/`aegis_reaper` `SECURITY DEFINER` functions, Stage A `NOLOGIN` + `REVOKE`, ownership & effective-privilege guards (`PR #19`) | **Implemented & Verified** (awaiting user merge approval) |
| **M8.2B** | 12-table `FORCE ROW LEVEL SECURITY` (`0016`), DB-enforced `security_audit_logs` immutability, API `require_active_organization` + `exec_db` tenant context | **Planned / Blocked on PR #19 merge** |
| **M8.3** | Registration policy (`ALLOW_PUBLIC_REGISTRATION`), legacy `console-auth` removal, security headers/CSP, API key rotation, output/log redaction, CI scanning | **Planned** |
| **M8.4** | Enterprise Operational Reliability (automated backup verification, alerts, resource limits, incident response) | **Planned** |
| **M9** | Advanced Agent Orchestration (multi-agent workflows, dependency graphs, human approval nodes) | **Planned** |
| **M10** | Enterprise Governance & Compliance Readiness (audit exports, retention/deletion workflows, access reviews) | **Planned** |
| **M11** | Commercial Product Readiness (plans, usage metering, onboarding, developer portal) | **Planned** |
