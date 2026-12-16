# ADR-0003: Strict Typing and Environment-Driven Configuration

- **Status:** Accepted
- **Date:** 2026-12-16

## Context

As an AI security and reliability platform, AEGIS must prevent configuration drift, secret leakage, and unvalidated data crossing API boundaries.

## Decision

1. Use **Pydantic v2** for all API request/response schemas and **`pydantic-settings`** for typed environment variable loading.
2. Never hardcode database credentials, API keys, or secrets in source files or `alembic.ini`; provide `.env.example` with safe local defaults only.
3. Enforce strict Python type annotations across `backend/app/` and validate with static analysis (`mypy`) and linting (`ruff`).

## Consequences

- **Positive:** Early detection of misconfigured environments, self-documenting OpenAPI schemas, and clear separation between internal errors and external HTTP responses.
- **Negative:** Slightly more boilerplate for schema definitions, which is offset by reduced runtime bugs.
