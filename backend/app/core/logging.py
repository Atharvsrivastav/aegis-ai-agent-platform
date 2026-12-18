"""Structured JSON / human-readable logging with correlation IDs and secret redaction."""

from __future__ import annotations

import json
import logging
import re
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from app.core.config import Settings

request_id_var: ContextVar[str | None] = ContextVar("aegis_request_id", default=None)
organization_id_var: ContextVar[str | None] = ContextVar("aegis_organization_id", default=None)
job_id_var: ContextVar[str | None] = ContextVar("aegis_job_id", default=None)
worker_id_var: ContextVar[str | None] = ContextVar("aegis_worker_id", default=None)
trace_id_var: ContextVar[str | None] = ContextVar("aegis_trace_id", default=None)

_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(?i)\b(authorization|x-api-key|x-session-token|x-session-hash|cookie|set-cookie)"
            r"\s*[:=]\s*(?:bearer\s+)?[^\s,;\"']+"
        ),
        r"\1=[REDACTED]",
    ),
    (
        re.compile(
            r"(?i)\b(password|passwd|secret|api_key|apikey|access_token|session_token|token)"
            r"\s*[:=]\s*[\"']?[^\s,;\"']+[\"']?"
        ),
        r"\1=[REDACTED]",
    ),
    (
        re.compile(r"\b(sk-(?:ant-|proj-)?[A-Za-z0-9_\-]{12,})"),
        "[REDACTED_KEY]",
    ),
    (
        re.compile(r"\b(ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,})"),
        "[REDACTED_KEY]",
    ),
    (
        re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*"),
        "Bearer [REDACTED]",
    ),
    (
        re.compile(r"(postgresql(?:\+\w+)?://[^:/\s]+:)[^@\s]+(@)"),
        r"\1[REDACTED]\2",
    ),
)


def redact_sensitive_text(value: str) -> str:
    """Scrub credentials, tokens, cookies, and DB passwords from log strings."""
    redacted = value
    for pattern, replacement in _REDACTION_PATTERNS:
        redacted = pattern.sub(replacement, redacted)
    return redacted


_SENSITIVE_KEY_NAMES: frozenset[str] = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "api_key",
        "apikey",
        "access_token",
        "session_token",
        "token",
        "authorization",
        "x-api-key",
        "x-session-token",
        "x-session-hash",
        "cookie",
        "set-cookie",
    }
)


def redact_sensitive_data(value: Any) -> Any:
    """Recursively scrub secrets from strings, lists, tuples, and dicts without mutation."""
    if isinstance(value, str):
        return redact_sensitive_text(value)
    if isinstance(value, list):
        return [redact_sensitive_data(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_sensitive_data(item) for item in value)
    if isinstance(value, dict):
        redacted_dict: dict[Any, Any] = {}
        for k, v in value.items():
            if isinstance(k, str) and k.lower() in _SENSITIVE_KEY_NAMES and v is not None:
                redacted_dict[k] = "[REDACTED]"
            else:
                redacted_dict[k] = redact_sensitive_data(v)
        return redacted_dict
    return value


class JsonLogFormatter(logging.Formatter):
    """Single-line UTC JSON log formatter for staging/production environments."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sensitive_text(record.getMessage()),
        }

        ctx_fields = {
            "request_id": getattr(record, "request_id", None) or request_id_var.get(),
            "organization_id": getattr(record, "organization_id", None)
            or organization_id_var.get(),
            "job_id": getattr(record, "job_id", None) or job_id_var.get(),
            "worker_id": getattr(record, "worker_id", None) or worker_id_var.get(),
            "trace_id": getattr(record, "trace_id", None) or trace_id_var.get(),
            "method": getattr(record, "method", None),
            "route": getattr(record, "route", None),
            "status_code": getattr(record, "status_code", None),
            "duration_ms": getattr(record, "duration_ms", None),
        }
        for key, val in ctx_fields.items():
            if val is not None:
                payload[key] = redact_sensitive_data(val)

        if record.exc_info:
            payload["exception"] = redact_sensitive_text(
                self.formatException(record.exc_info)
            )

        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


class HumanLogFormatter(logging.Formatter):
    """Human-readable UTC formatter with secret redaction for local development."""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        msg = redact_sensitive_text(record.getMessage())
        req_id = request_id_var.get()
        suffix = f" [req={req_id}]" if req_id else ""
        base = f"{ts} {record.levelname} [{record.name}]{suffix} {msg}"
        if record.exc_info:
            base += "\n" + redact_sensitive_text(self.formatException(record.exc_info))
        return base


def configure_logging(settings: Settings) -> None:
    """Configure root logging with JSON in production/staging or human format locally."""
    root = logging.getLogger()
    level = getattr(logging, settings.log_level, logging.INFO)
    root.setLevel(level)

    formatter: logging.Formatter = (
        JsonLogFormatter()
        if settings.environment in {"production", "staging"}
        else HumanLogFormatter()
    )

    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(formatter)
        root.addHandler(handler)
    else:
        for existing in root.handlers:
            existing.setFormatter(formatter)
