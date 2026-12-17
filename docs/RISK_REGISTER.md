# AEGIS Risk Register

| Risk ID | Area | Severity | Current Mitigation | Residual Risk / Next Action |
|---|---|---|---|---|
| `RISK-01` | Database-level tenant isolation (`AEGIS-SEC-01`) | Medium | Application-level scoping (`M7.2`–`M7.5`) + M8.2A `session_user` queue/exec separation (PR #19) | API `aegis_app` & `exec_db` `FORCE RLS` (`0016`) deferred to **M8.2B** |
| `RISK-02` | In-flight external LLM/tool HTTP calls on worker revocation | Medium | Stage A `NOLOGIN` + `REVOKE` + `lease_token_hash = NULL` + Stage B `pg_terminate_backend` | External HTTP calls continue until OS worker/container termination or cooperative heartbeat cancellation |
| `RISK-03` | Audit log DB immutability | Medium | App-layer `before_flush` immutability + `after_begin` tenant context (`M8.1`) | DB-level `REVOKE UPDATE, DELETE` & `FORCE RLS` on `security_audit_logs` deferred to **M8.2B** |
| `RISK-04` | Public registration & legacy auth surface (`AEGIS-SEC-04`, `SEC-05`) | Medium | Rate-limited endpoints (`M8.1`) | `ALLOW_PUBLIC_REGISTRATION` & `/api/v1/console-auth` removal scoped to **M8.3** |
| `RISK-05` | Supply-chain & HTTP security headers (`AEGIS-SEC-06`, `SEC-10`) | Medium | Lockfiles (`uv.lock`, `package-lock.json`), non-root Docker images | Automated `pip-audit`/`npm audit`/Trivy & CSP/headers scoped to **M8.3** / **M8.5** |
