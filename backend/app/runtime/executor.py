"""Bounded PydanticAI agent execution engine with stage span instrumentation."""

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError
from pydantic_ai import Agent, Tool, UsageLimits
from pydantic_ai.exceptions import UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.settings import ModelSettings

from app.core.config import Settings
from app.runtime.provider_registry import get_model_capability
from app.runtime.providers import (
    ProviderConfigurationError,
    classify_provider_exception,
    estimate_cost_usd,
    resolve_model,
)
from app.runtime.schemas import (
    AgentConfiguration,
    ExecutionResult,
    RunError,
    StructuredAgentOutput,
    TokenUsage,
)
from app.telemetry.tracer import ExecutionTracer
from app.tools.guard import ToolGuard, ToolPermissionDeniedError
from app.tools.registry import DEFAULT_TOOL_REGISTRY

logger = logging.getLogger(__name__)


def _format_user_input(prompt: str, context: dict[str, Any]) -> str:
    """Build a deterministic user message from prompt and optional context."""
    if not context:
        return prompt
    serialized_context = json.dumps(context, sort_keys=True)
    return f"{prompt}\n\nContext:\n{serialized_context}"


def _build_guarded_tools(tool_guard: ToolGuard) -> list[Tool[None]]:
    """Build PydanticAI Tool wrappers backed by ToolGuard."""
    tools: list[Tool[None]] = []
    for spec in DEFAULT_TOOL_REGISTRY.list_specs():
        def _make_handler(name: str) -> Callable[..., dict[str, Any]]:
            def _handler(**kwargs: Any) -> dict[str, Any]:
                return tool_guard.invoke(name, kwargs)

            return _handler

        tools.append(
            Tool.from_schema(
                function=_make_handler(spec.name),
                name=spec.name,
                description=spec.description,
                json_schema=spec.args_schema.model_json_schema(),
                takes_ctx=False,
            )
        )
    return tools


class AgentExecutor:
    """Executes AgentDefinitions with strict validation, timeouts, and token budgets."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def execute(
        self,
        *,
        model_provider: str,
        model_name: str,
        system_prompt: str,
        config: AgentConfiguration,
        prompt: str,
        context: dict[str, Any],
        tracer: ExecutionTracer | None = None,
        tool_guard: ToolGuard | None = None,
        timeout_override_seconds: float | None = None,
        max_total_tokens_override: int | None = None,
        provider_credentials: dict[str, str] | None = None,
        provider_config: dict[str, Any] | None = None,
    ) -> ExecutionResult:
        """Execute a single agent run with bounded duration, token limits, and spans."""
        active_tracer = tracer or ExecutionTracer()

        effective_timeout: float = min(
            float(config.timeout_seconds),
            float(self._settings.max_execution_timeout_seconds),
        )
        if timeout_override_seconds is not None:
            effective_timeout = min(effective_timeout, timeout_override_seconds)

        effective_token_budget = min(
            config.max_total_tokens,
            self._settings.max_allowed_total_tokens,
        )
        if max_total_tokens_override is not None:
            effective_token_budget = min(
                effective_token_budget, max_total_tokens_override
            )

        if effective_timeout <= 0:
            return ExecutionResult(
                status="timed_out",
                error=RunError(
                    category="timeout",
                    message="Remaining execution deadline expired before invocation.",
                    retryable=True,
                ),
            )
        if effective_token_budget <= 0:
            return ExecutionResult(
                status="failed",
                error=RunError(
                    category="budget_exceeded",
                    message="Remaining token budget exhausted before invocation.",
                    retryable=False,
                ),
            )

        with active_tracer.span(
            "agent_initialization",
            metadata={"provider": model_provider, "model": model_name},
        ) as init_meta:
            user_message = _format_user_input(prompt, context)
            cap = get_model_capability(model_provider, model_name)
            if cap is not None and not cap.supports_temperature:
                model_settings = ModelSettings(max_tokens=config.max_tokens)
            else:
                model_settings = ModelSettings(
                    temperature=config.temperature,
                    max_tokens=config.max_tokens,
                )
            usage_limits = UsageLimits(total_tokens_limit=effective_token_budget)
            init_meta["timeout_seconds"] = effective_timeout
            init_meta["max_total_tokens"] = effective_token_budget
            init_meta["input_chars"] = len(user_message)

        try:
            with active_tracer.span(
                "provider_resolution",
                metadata={"provider": model_provider, "model": model_name},
            ):
                model = resolve_model(
                    provider=model_provider,
                    model_name=model_name,
                    settings=self._settings,
                    config=config,
                    credentials=provider_credentials,
                    connection_config=provider_config,
                )
        except ProviderConfigurationError as exc:
            return ExecutionResult(
                status="failed",
                error=RunError(
                    category="provider_auth_error",
                    message=str(exc),
                    retryable=False,
                ),
            )

        tools = _build_guarded_tools(tool_guard) if tool_guard is not None else []
        agent: Agent[None, StructuredAgentOutput] = Agent(
            model=model,
            output_type=StructuredAgentOutput,
            instructions=system_prompt,
            tools=tools,
            retries=0,
        )

        try:
            with active_tracer.span(
                "model_invocation",
                metadata={"provider": model_provider, "model": model_name},
            ):
                run_result = await asyncio.wait_for(
                    agent.run(
                        user_message,
                        model_settings=model_settings,
                        usage_limits=usage_limits,
                    ),
                    timeout=effective_timeout,
                )
        except TimeoutError:
            logger.warning("Agent execution timed out after %ss", effective_timeout)
            return ExecutionResult(
                status="timed_out",
                error=RunError(
                    category="timeout",
                    message=f"Execution exceeded timeout of {effective_timeout}s.",
                    retryable=True,
                ),
            )
        except UsageLimitExceeded:
            return ExecutionResult(
                status="failed",
                error=RunError(
                    category="budget_exceeded",
                    message=(
                        f"Execution exceeded token budget of {effective_token_budget} tokens."
                    ),
                    retryable=False,
                ),
            )
        except ToolPermissionDeniedError as exc:
            return ExecutionResult(
                status="failed",
                error=RunError(
                    category="tool_permission_denied",
                    message=str(exc),
                    retryable=False,
                ),
            )
        except (UnexpectedModelBehavior, ValidationError):
            with active_tracer.span(
                "structured_output_validation",
                metadata={"schema": "StructuredAgentOutput", "valid": False},
            ):
                pass
            return ExecutionResult(
                status="failed",
                error=RunError(
                    category="validation_error",
                    message="Agent output failed structured output validation.",
                    retryable=False,
                ),
            )
        except Exception as exc:
            logger.warning("Agent execution failed with %s", type(exc).__name__)
            known_secrets = tuple(
                v for v in (provider_credentials or {}).values() if v
            )
            return ExecutionResult(
                status="failed",
                error=classify_provider_exception(exc, known_secrets=known_secrets),
            )

        with active_tracer.span(
            "structured_output_validation",
            metadata={"schema": "StructuredAgentOutput", "valid": True},
        ):
            validated_output = run_result.output

        with active_tracer.span("token_usage_collection") as usage_meta:
            raw_usage = run_result.usage
            input_tokens = int(raw_usage.input_tokens or 0)
            output_tokens = int(raw_usage.output_tokens or 0)
            total_tokens = int(raw_usage.total_tokens or (input_tokens + output_tokens))
            token_usage = TokenUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=total_tokens,
            )
            usage_meta["input_tokens"] = input_tokens
            usage_meta["output_tokens"] = output_tokens
            usage_meta["total_tokens"] = total_tokens

        if token_usage.total_tokens > effective_token_budget:
            return ExecutionResult(
                status="failed",
                token_usage=token_usage,
                error=RunError(
                    category="budget_exceeded",
                    message=(
                        f"Token usage ({token_usage.total_tokens}) exceeded "
                        f"budget ({effective_token_budget})."
                    ),
                    retryable=False,
                ),
            )

        estimated_cost = estimate_cost_usd(model_provider, model_name, token_usage)
        return ExecutionResult(
            status="completed",
            output=validated_output,
            token_usage=token_usage,
            estimated_cost=estimated_cost,
        )
