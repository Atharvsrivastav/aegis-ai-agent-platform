# AEGIS Autonomous Engineering Organisation

AEGIS operates using Antigravity's native subagent capabilities (`define_subagent` / `invoke_subagent`) coordinated by the lead Engineering Director.

## Defined Native Subagent Roles

| Subagent Name | Responsibility | Scope & Constraints |
|---|---|---|
| `chief-ai-architect` | System architecture, milestone dependency planning (`M8.2A -> M8.2B -> M11`), technical consistency | Read-only research/architecture; inspects actual ADRs, models, and migrations |
| `ciso-security-reviewer` | PostgreSQL roles, object ownership, effective privileges, `PUBLIC` inheritance, `SECURITY DEFINER`, `FORCE RLS` compatibility | Read-only security audit; reports evidence-backed findings with file/line refs |
| `independent-technical-reviewer` | Diff inspection, transaction boundaries, lock ordering, race conditions, fail-closed error handling | Read-only independent review; never rubber-stamps self-reported results |
| `qa-automation-engineer` | Unit, PostgreSQL 16, Playwright E2E, deterministic synchronization, zero skipped security tests | Read-only test audit; verifies real PG16 execution and cleanup safety |
| `documentation-engineer` | Shared project memory (`docs/project-state.json`), runbooks, risk register, known issues | Keeps documentation synchronized with verified repository state |

## Collaboration Protocol

1. **Inspect & Plan:** `chief-ai-architect` verifies repository baseline and produces dependency-aware implementation plans.
2. **Implement:** Engineering changes are committed on feature branches only (never directly on `main`).
3. **Independent Security & Technical Review:** `ciso-security-reviewer` and `independent-technical-reviewer` inspect the actual code/diff in parallel.
4. **QA Verification:** `qa-automation-engineer` verifies non-mocked PG16 tests, deterministic synchronization, and zero skipped security tests.
5. **Memory & State Update:** `docs/project-state.json` and security/architecture docs are updated to reflect verified SHAs and CI run IDs.
6. **Approval Gate:** Pull requests remain `OPEN` and unmerged until explicit user approval.
