# ADR-0002: PostgreSQL, SQLAlchemy 2.0, and Alembic (Deferring Redis)

- **Status:** Accepted
- **Date:** 2026-12-16

## Context

AEGIS requires durable, ACID-compliant persistence for agent runs, structured execution traces, tool permission policies, and evaluation records. Additionally, the platform stack includes Redis as a potential infrastructure component.

## Decision

1. Use **PostgreSQL 16** as the primary datastore, accessed via **SQLAlchemy 2.0** and **psycopg 3**, with schema evolution managed by **Alembic**.
2. **Defer Redis** until a concrete workload (such as distributed rate limiting, short-lived caching, or background job brokering) requires it.

## Consequences

- **Positive:** Minimal initial infrastructure footprint; strong relational integrity combined with JSONB flexibility for future trace payloads; deterministic schema migrations.
- **Negative:** Long-running agent executions will initially run in-process or via FastAPI background tasks until a dedicated queue is warranted.
