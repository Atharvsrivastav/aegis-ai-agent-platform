# ADR-0001: Modular Monolith Backend Architecture

- **Status:** Accepted
- **Date:** 2026-12-16

## Context

AEGIS will eventually encompass agent execution, execution tracing, tool permission enforcement, output evaluation, and cost analytics. Splitting these into separate microservices at project inception would introduce network serialization overhead, distributed transaction complexity, and deployment friction before domain boundaries stabilize.

## Decision

We will build the AEGIS backend as a **modular monolith** using FastAPI, organizing domain capabilities into cohesive Python packages under `backend/app/` with explicit Pydantic schemas and service interfaces.

## Consequences

- **Positive:** Faster iteration, simpler local development, single database transaction boundary, and lower operational overhead.
- **Negative:** Requires discipline to enforce module boundaries in code reviews so domains do not become tightly coupled.
- **Reversibility:** Well-defined internal interfaces allow extracting high-throughput components (e.g., async evaluation workers) into separate processes later.
