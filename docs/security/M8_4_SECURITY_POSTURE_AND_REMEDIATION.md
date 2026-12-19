# AEGIS M8.4 — Security Posture, Vulnerability Remediation & Governance Assessment

**Date:** `2026-12-19`  
**Base `main` SHA:** `5178f54dbeb2aa279ead093c481cba30b2f07c12`  
**Repository:** `Atharvsrivastav/aegis-ai-agent-platform`  
**Scope Note:** Documentation and `.github/CODEOWNERS` governance only. No application code, database, dependency, or production security controls were modified in this PR.

---

## 1. Branch Protection Evidence Provenance
- **Reported settings (from earlier `gh api` PUT/GET session):**
  - `required_approving_review_count`: `1` (self-approval natively blocked by GitHub)
  - `dismiss_stale_reviews`: `true`
  - `require_last_push_approval`: `true`
  - `required_conversation_resolution`: `true`
  - `enforce_admins`: `true`
  - `allow_force_pushes`: `false`, `allow_deletions`: `false`, `allow_auto_merge`: `false`
  - `required_status_checks` (`strict: true`):
    1. `Backend Lint, Typecheck, Migrations & Tests`
    2. `Docker Build, Compose Validation, Health & PG Restore Drill`
    3. `Frontend Typecheck, Lint, Test, Build & Playwright E2E`
- **Reproducibility / permission caveat:** Tokens without repository-administration scope receive HTTP `403` on `branches/main/protection` and cannot independently re-fetch these settings. Treat the above values as reported from the authenticated owner CLI session until re-verified by an admin-scoped token or GitHub Settings UI.
- **CI Permissions:** Both workflows declare `permissions: { contents: read }`.
- **PR Trigger Coverage:** `pull_request.paths` removed from both workflows; all 3 required checks execute on every PR targeting `main`.

---

## 2. Vulnerability Exception Remediation Findings (`docs/security/vulnerability-exceptions.json`)
All 5 temporary high/critical exceptions expire **`2027-01-31`** and are validated by `frontend/scripts/check-npm-audit.mjs`:

| Package | Installed Version | Advisories | Severity | Dependency Path | Candidate Upgrade (Untested) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `tinypool` | `1.1.1` | `GHSA-5gmw-xhrv-c9v3`, `GHSA-85c8-ppgw-ccpr` | Critical | Transitive devDependency via `vitest@3.2.7` | `vitest@5.1.2` (breaking major upgrade; compatibility untested) |
| `postcss` | `8.4.31` | `GHSA-6g55-p6wh-862q`, `GHSA-r28c-9q8g-f849` | High | Nested build-time dependency inside `next@15.5.31` | `next@16.5.3` (breaking major upgrade; compatibility untested) |
| `zod` | `3.25.76` | `GHSA-mrhx-c7xc-m3w5` | High | Direct runtime dependency (BFF validation) | `zod@4.6.7` (breaking major upgrade; compatibility untested; currently mitigated by `parseBoundedJson`) |

**Decision:** No major upgrades are performed in this PR, no upgrade is claimed safe without compatibility testing, and no expiry dates are extended.

---

## 3. Code Ownership (`.github/CODEOWNERS`)
`.github/CODEOWNERS` assigns `@Atharvsrivastav` (the verified repository owner) to all security-sensitive backend auth/rate-limit/audit/org/tenant-context paths, worker orchestration & provisioning, Alembic migrations, frontend auth/BFF routes, `docker-compose.prod.yml`, CI workflows, and `docs/security/`.

- **Limitation:** Assigning the sole repository owner (`@Atharvsrivastav`) does **not** create independent peer review.
- **Rollout guidance:** Keep `require_code_owner_reviews: false` while there is only one human reviewer to avoid deadlocking maintenance; enable it only after a second eligible human reviewer is added.

---

## 4. Signed Commits Assessment
- **Current status:** `required_signatures: false` on `main`.
- **Recommendation:** Do **not** enable `required_signatures` until local SSH/GPG commit signing is configured and verified on a feature branch.

---

## 5. Remaining Risks & Next Priorities
1. Test and ship dedicated major-upgrade PRs for `zod@4.6.7`, `vitest@5.1.2`, and `next@16.5.3` before exception expiry (`2027-01-31`).
2. Add a second human reviewer / security owner before enabling `require_code_owner_reviews: true`.
3. Configure local commit signing before enabling `required_signatures: true`.
