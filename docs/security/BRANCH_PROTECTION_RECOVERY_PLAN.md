# AEGIS — Branch Protection Recovery Plan

**Target Branch:** `main`  
**Repository:** `Atharvsrivastav/aegis-ai-agent-platform`  
**Requires:** GitHub repository-owner permissions (not executed by this PR)

---

## 1. Required Pull Request Review Controls
Configure under **Settings → Branches → Branch protection rules (`main`)** (or Repository Rulesets):
- **Require a pull request before merging:** `Enabled`
- **Required approving human reviews:** Minimum **`1`** (`required_approving_review_count: 1`)
- **Prevent self-approval:** Authors cannot approve their own PR (enforced natively by GitHub when `required_approving_review_count >= 1`).
- **Dismiss stale pull request approvals when new commits are pushed:** `Enabled` (`dismiss_stale_reviews: true`)
- **Require approval of the most recent reviewable push:** `Enabled` (`require_last_push_approval: true`)
- **Require conversation resolution before merging:** `Enabled` (`required_conversation_resolution: true`)

---

## 2. Required Status Checks (Verified from Workflow YAML)
Exact job check names verified from `.github/workflows/backend-ci.yml` and `.github/workflows/frontend-ci.yml`:
1. **`Backend Lint, Typecheck, Migrations & Tests`** (`.github/workflows/backend-ci.yml`)
2. **`Docker Build, Compose Validation, Health & PG Restore Drill`** (`.github/workflows/backend-ci.yml`)
3. **`Frontend Typecheck, Lint, Test, Build & Playwright E2E`** (`.github/workflows/frontend-ci.yml`)

Enable **Require branches to be up to date before merging** (`strict: true`).

---

## 3. Additional Merge & Bypass Restrictions
- **Prevent direct pushes to `main`:** Enforced by requiring PRs before merging.
- **Restrict force pushes & deletions:** `allow_force_pushes: false`, `allow_deletions: false`.
- **Do not allow bypassing the above settings:** `enforce_admins: true`.
- **Disable unauthorized auto-merge:** Disable **Allow auto-merge** under **Settings → General → Pull Requests** unless explicitly approved by the repository owner.
- **Prevent stacked PR premature merge:** Never merge a stacked child PR into `main` before its parent PR is approved, merged, and the child PR is rebased onto updated `main`.

---

## 4. Authorized Emergency Bypass Procedure
1. Only the repository owner may temporarily lift a rule during a verified P0 production incident.
2. Record incident justification, exact commit SHA, approving owner, and timestamp in a follow-up incident ticket.
3. Re-enable all protections immediately after the emergency fix lands and open a post-incident review PR.
