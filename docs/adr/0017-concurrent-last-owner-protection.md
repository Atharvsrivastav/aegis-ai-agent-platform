# ADR-0017: Concurrent Last-Owner Protection & Lock Ordering (M7.5)

- **Status:** Accepted
- **Date:** 2026-12-17
- **Deciders:** AEGIS Architecture & Security Engineering

## Context

Every active non-legacy `Organization` in AEGIS must retain at least one active `owner` membership (`role = 'owner' AND status = 'active'`). If two concurrent transactions attempt to demote, suspend, or revoke the last two active Owners simultaneously under PostgreSQL `READ COMMITTED`, locking only the target `OrganizationMembership` rows allows both transactions to observe `active_owner_count == 2` and leave the organization with zero active Owners.

## Decision

All membership mutations (`update_membership_role_or_status` in `backend/app/services/auth_service.py` and `add_organization_member` in `backend/app/services/organization_service.py`) enforce a strict database-level lock ordering protocol on PostgreSQL:

1. **Lock `Organization` row first (`SELECT ... FROM organizations WHERE id = :org_id FOR UPDATE`):** Serializes all membership mutations within a single organization while allowing concurrent membership operations across different organizations.
2. **Lock target `OrganizationMembership` row second (`FOR UPDATE`):** Prevents concurrent updates to the same membership.
3. **Count active Owners & apply mutation under the lock:** While holding the `Organization` row lock, count active Owners (`role = 'owner' AND status = 'active'`). If the mutation would transition an active Owner to a non-owner or non-active state and `active_owner_count <= 1`, raise `AuthConflictError` (HTTP `409 Conflict`) and roll back safely.

## Verification

- `test_postgres_concurrent_last_owner_protection_and_membership_races` (`backend/tests/test_postgres_integration.py`) exercises `Barrier(2)` and `Barrier(4)` concurrent PostgreSQL 16 races across separate sessions for mutual demotion, mutual revocation, mutual suspension, and mixed owner assignment/demotion across two organizations.

## Consequences

- **Positive:** Zero-owner organizations are prevented under concurrent PostgreSQL `READ COMMITTED` transactions; consistent `Organization -> OrganizationMembership` lock ordering prevents deadlocks.
- **Limitation:** SQLite unit tests do not support `FOR UPDATE` row locking and therefore only verify sequential invariant logic; PostgreSQL 16 integration tests are required to prove concurrency safety.
