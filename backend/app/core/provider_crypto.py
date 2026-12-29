"""AES-256-GCM authenticated encryption and redaction for provider BYOK credentials."""

from __future__ import annotations

import json
import re
import uuid

from app.core.webhook_crypto import (
    WebhookCryptoError,
    decrypt_webhook_secret,
    encrypt_webhook_secret,
)

_PROVIDER_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"ASIA[0-9A-Z]{16}"),
    re.compile(r"gsk_[A-Za-z0-9]{16,}"),
    re.compile(r"or-[A-Za-z0-9_-]{16,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]+", re.IGNORECASE),
    re.compile(r"(api[_-]?key|secret|token|password)\s*[:=]\s*\S+", re.IGNORECASE),
)


class ProviderCryptoError(ValueError):
    """Raised when provider credential encryption, decryption, or validation fails."""


def build_provider_aad(organization_id: uuid.UUID, connection_id: uuid.UUID) -> bytes:
    """Bind ciphertext to the owning organization and connection IDs."""
    return f"aegis-provider:{organization_id}:{connection_id}".encode("ascii")


def mask_secret_hint(secret: str) -> str:
    """Return a non-reversible masked hint (e.g., '****1a2b') for UI display."""
    cleaned = secret.strip()
    if len(cleaned) <= 4:
        return "****"
    return f"****{cleaned[-4:]}"


def redact_provider_secrets(message: str, known_secrets: tuple[str, ...] = ()) -> str:
    """Scrub known secret values and common provider token patterns from logs/errors."""
    redacted = message
    for secret in known_secrets:
        if secret and len(secret) >= 4 and secret in redacted:
            redacted = redacted.replace(secret, "[REDACTED]")
    for pattern in _PROVIDER_SECRET_PATTERNS:
        redacted = pattern.sub("[REDACTED]", redacted)
    return redacted


def encrypt_provider_credentials(
    credentials: dict[str, str],
    *,
    key_b64: str,
    key_id: str,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
) -> tuple[bytes, str]:
    """Encrypt a non-empty credential dictionary using AES-256-GCM bound to org/connection."""
    cleaned = {k: v for k, v in credentials.items() if v and v.strip()}
    if not cleaned:
        raise ProviderCryptoError("At least one non-empty credential field is required.")
    plaintext = json.dumps(cleaned, sort_keys=True, separators=(",", ":"))
    try:
        encrypted = encrypt_webhook_secret(
            plaintext,
            key_b64=key_b64,
            key_id=key_id,
            associated_data=build_provider_aad(organization_id, connection_id),
        )
    except WebhookCryptoError as exc:
        raise ProviderCryptoError(str(exc)) from exc
    return encrypted.ciphertext, encrypted.key_id


def decrypt_provider_credentials(
    ciphertext: bytes,
    *,
    key_id: str,
    current_key_b64: str,
    current_key_id: str,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    previous_key_b64: str | None = None,
    previous_key_id: str | None = None,
) -> dict[str, str]:
    """Decrypt and validate a stored provider credential dictionary."""
    try:
        plaintext = decrypt_webhook_secret(
            ciphertext,
            key_id=key_id,
            current_key_b64=current_key_b64,
            current_key_id=current_key_id,
            previous_key_b64=previous_key_b64,
            previous_key_id=previous_key_id,
            associated_data=build_provider_aad(organization_id, connection_id),
        )
    except WebhookCryptoError as exc:
        raise ProviderCryptoError(str(exc)) from exc
    try:
        parsed = json.loads(plaintext)
    except json.JSONDecodeError as exc:
        raise ProviderCryptoError("Decrypted provider credentials are not valid JSON.") from exc
    if not isinstance(parsed, dict):
        raise ProviderCryptoError("Decrypted provider credentials must be a JSON object.")
    return {str(k): str(v) for k, v in parsed.items() if isinstance(v, str)}
