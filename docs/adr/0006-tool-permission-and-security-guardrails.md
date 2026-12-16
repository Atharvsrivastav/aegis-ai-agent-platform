# ADR-0006: Milestone 3 Default-Deny Tool Registry, Policy Guardrails, and Audit Logging

- **Status:** Accepted
- **Date:** 2026-12-17

## Context

With Milestone 1 (Agent Execution Runtime) and Milestone 2 (Observability & Cost Intelligence) in place, AEGIS must support controlled tool invocation by agents without exposing the host to arbitrary code execution, prompt-injected tool abuse, malformed arguments, or unaudited side effects.

## Threat Model Summary

1. **Unauthorized Tool Access (Prompt Injection / Misconfiguration)**: An agent attempts to invoke a tool not explicitly granted to it.
2. **Argument Injection / Oversized Payloads**: Hallucinated or adversarial arguments bypass expected types, exceed size bounds, or include blocked patterns.
3. **Unbounded Tool Call Loops**: Repeated tool calls exhaust execution budgets.
4. **Arbitrary Code / Network / Filesystem Access**: Exposing `eval`, shell commands, or arbitrary HTTP fetchers creates RCE and SSRF risks.

## Decision

1. **Default-Deny Policy Engine (`ToolPolicy`)**: Every `(agent_id, tool_name)` pair defaults to **deny**. A tool may execute only when an active `ToolPolicy` with `effect="allow"` exists for that agent and `tool_name` is registered in the built-in `ToolRegistry`.
2. **Strict Schema & Constraint Validation**: Each registered tool defines a strict Pydantic v2 `BaseModel` (`extra="forbid"`) for arguments. Arguments are validated before execution and checked against policy `argument_constraints` (`max_arg_bytes`, `blocked_substrings`).
3. **Bounded Safe Built-In Registry**: Milestone 3 registers only deterministic, side-effect-free built-in tools (`echo`, `utc_now`, `text_stats`, `safe_math` using AST-only arithmetic). Shell execution, arbitrary Python `eval`/`exec`, arbitrary filesystem I/O, and outbound HTTP tools are explicitly excluded.
4. **Mandatory Audit Logging (`ToolAuditLog`) & Span Instrumentation**: Every allowed and denied tool invocation attempt is persisted to `tool_audit_logs` and recorded as a `tool_invocation:<tool_name>` child span in `ExecutionTracer`.

## Consequences

- **Positive:** Prevents unauthorized tool execution by default; creates a complete audit trail for compliance and incident investigation; eliminates RCE/SSRF surfaces in the built-in registry.
- **Negative:** External/custom HTTP or database tools require explicit future sandboxing and SSRF/egress controls before registration.
