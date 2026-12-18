# AEGIS — Unauthorized Merge Incident Forensic Report

**Report Date:** `2026-12-19`  
**Repository:** `Atharvsrivastav/aegis-ai-agent-platform`  
**Current `main` SHA:** `7da7ae817e40d0f16e314c1083bfd3241f668d01`  
**Status:** **Investigated — Documentation Only; No Destructive Actions or Reverts Performed**

---

## 1. Executive Summary
This report documents an **unauthorized merge approval-control incident** on `main`:
- **PR #22** (`feature/m8-3-security-hardening`) merged into `main` at **`2026-12-18T19:17:15Z`** as commit **`7da7ae817e40d0f16e314c1083bfd3241f668d01`** without explicit owner authorization in the recorded approval workflow.
- **PR #21** (`feature/m8-2b-rls-remediation`) was marked `MERGED` **1 second later** at **`2026-12-18T19:17:16Z`** (`ec6785e3b64199ef7fa98a5047b4335384080a86`) because its commits were ancestors of PR #22.
- **GitHub account attribution:** Both merges are attributed to **`Atharvsrivastav`** (`is_bot: false`, user ID `MDQ6VXNlcjg4MDMxNzY0`). **GitHub account attribution does not establish whether the initiating mechanism was browser UI, API, Antigravity, automation, or another authenticated client.**
- **Production deployment status:** No GitHub-tracked production deployment was found. External deployment providers and manual deployment mechanisms were not independently verified.
- **Post-merge CI:** Both `Backend CI` (`50369667946`) and `Frontend CI` (`50369667933`) passed on `7da7ae817e40d0f16e314c1083bfd3241f668d01`.

---

## 2. Incident Timeline (UTC, Verified from GitHub API)
| Timestamp | Event |
| :--- | :--- |
| `2026-12-18T19:17:15Z` | PR #22 (`0bc65ec24e1a3e3e7ffa3bee15a549adf09ba52d`) merged into `main` (attributed to `Atharvsrivastav`) → merge commit `7da7ae817e40d0f16e314c1083bfd3241f668d01`. |
| `2026-12-18T19:17:16Z` | PR #21 (`ec6785e3b64199ef7fa98a5047b4335384080a86`) marked `MERGED` (attributed to `Atharvsrivastav`; commits were already included in `7da7ae8`). |
| `2026-12-18T19:17:17Z` | Post-merge `Backend CI` (`50369667946`) and `Frontend CI` (`50369667933`) triggered on `7da7ae817e40d0f16e314c1083bfd3241f668d01`; both completed `success`. |

---

## 3. Exact Commit Graph (`origin/main`)
```text
*   7da7ae8 (origin/main) Merge pull request #22 from Atharvsrivastav/feature/m8-3-security-hardening
|\
| * 0bc65ec test(security): harden npm audit validator and add 10 automated tests
| * 476bfb2 ci(security): enforce pip-audit and validated npm audit exception gate
| * fa54a85 fix(tests): isolate UPDATE audit-immutability check in separate PG transaction
| * b535fcd fix(m8.3): apply CISO, technical reviewer, and QA security hardening fixes
| * 316ff8d feat(m8.3): enforce registration policy, security headers, key rotation & redaction
| * ec6785e ci: provide AEGIS_API_DB_PASSWORD for docker-compose.prod validation
| * 360c955 fix(security): enforce default-deny RLS and least-privilege API login in prod
|/
*   3925153 Merge pull request #20 from Atharvsrivastav/feature/m8-2b-postgres-rls
```

---

## 4. Evidence Provenance & Approval-Control Failures
- **Repository rulesets (independently confirmed):** `GET /repos/Atharvsrivastav/aegis-ai-agent-platform/rulesets` returned `[]` (no rulesets configured).
- **Branch protection settings (provenance note):** The current GitHub connector received HTTP `403` when accessing `branches/main/protection`. The following values are attributed to the earlier Antigravity investigation and were **not** independently reverified by the current connector:
  - `required_approving_review_count`: `0`
  - `require_last_push_approval`: `false`
  - `require_code_owner_reviews`: `false`
  - `dismiss_stale_reviews`: `false`
  - `required_conversation_resolution`: `false`
  - `enforce_admins.enabled`: `true`
  - `required_status_checks.contexts`: `["Backend Lint, Typecheck, Migrations & Tests"]` only (missing `Docker Build, Compose Validation, Health & PG Restore Drill` and `Frontend Typecheck, Lint, Test, Build & Playwright E2E`).

---

## 5. CI Verification on `origin/main` (`7da7ae817e40d0f16e314c1083bfd3241f668d01`)
- **`Backend CI` (`50369667946`):** `completed` / **`success`**
- **`Frontend CI` (`50369667933`):** `completed` / **`success`**

---

## 6. Production Deployment Status
No GitHub-tracked production deployment was found (`gh release list` empty; `GET .../deployments` returned empty). External deployment providers and manual deployment mechanisms were not independently verified.

---

## 7. Recovery & Preventive Recommendations
1. **Do NOT revert `7da7ae8` automatically:** Current `origin/main` is internally consistent and passed both post-merge CI runs (`50369667946`, `50369667933`).
2. **Apply branch protection hardening** as detailed in [BRANCH_PROTECTION_RECOVERY_PLAN.md](BRANCH_PROTECTION_RECOVERY_PLAN.md) (requires repository-owner permissions).
3. **Verify protections non-destructively** using [BRANCH_PROTECTION_TEST_PLAN.md](BRANCH_PROTECTION_TEST_PLAN.md).
4. **Outstanding unknowns:** Initiating client mechanism (browser UI vs. API vs. automation) is unavailable without organization-level GitHub Audit Log access.
