# AEGIS — Branch Protection Non-Destructive Test Plan

**Scope:** Verification of hardened `main` branch protection rules without destructive actions on `main`.

| # | Scenario | Procedure (Non-Destructive) | Expected Result |
| :--- | :--- | :--- | :--- |
| 1 | PR without approval cannot merge | Open a harmless draft/docs PR targeting `main` with passing CI and zero approvals. | Merge button disabled; API returns `405` / blocked status. |
| 2 | PR author cannot satisfy independent approval | Attempt to merge a PR with no approving review from another eligible reviewer (note: GitHub prohibits the PR author from submitting an `APPROVE` review on their own PR). | Self-approval is rejected/unavailable; at least one eligible reviewer other than the PR author must approve. |
| 3 | New commits invalidate stale approval | Obtain one independent approving review on a test PR, then push an empty docs commit. | Previous approval is dismissed (`dismiss_stale_reviews: true`); PR requires re-approval. |
| 4 | Latest push requires approval | Push a follow-up commit after an earlier review on a test PR. | Approval of the most recent reviewable push (`require_last_push_approval: true`) is enforced before merge. |
| 5 | Unresolved conversations block merge | Add a review comment thread on a test PR and leave it unresolved. | Merge blocked until all conversations are resolved. |
| 6 | Failed Backend CI blocks merge | Open a test PR that intentionally fails `Backend Lint, Typecheck, Migrations & Tests`. | Merge blocked. |
| 7 | Failed Frontend CI blocks merge | Open a test PR that intentionally fails `Frontend Typecheck, Lint, Test, Build & Playwright E2E`. | Merge blocked. |
| 8 | Failed Docker/Compose validation blocks merge | Open a test PR that intentionally fails `Docker Build, Compose Validation, Health & PG Restore Drill`. | Merge blocked. |
| 9 | Direct pushes to `main` are rejected | Attempt `git push --dry-run` or push a non-fast-forward/test commit to `main` from a non-bypass token. | Rejected by remote branch protection. |
| 10 | Unauthorized bypass attempts are rejected | Attempt merge via a standard token/bot without bypass permissions while checks/approvals are missing. | Rejected (`enforce_admins: true` / no bypass list). |

Close all temporary test PRs and delete temporary test branches after verification. Do **not** merge test PRs into `main`.
