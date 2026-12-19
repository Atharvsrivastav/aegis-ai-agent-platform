"""AES-256-GCM authenticated encryption and HMAC-SHA256 signing for webhook secrets."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import time
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_NONCE_BYTES = 12
_KEY_BYTES = 32
_GCM_TAG_BYTES = 16
_HEX_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
DEFAULT_SIGNATURE_TOLERANCE_SECONDS = 300


class WebhookCryptoError(ValueError):
    """Raised when webhook secret encryption, decryption, or key validation fails."""


@dataclass(frozen=True)
class EncryptedWebhookSecret:
    """Ciphertext envelope (nonce || ciphertext || tag) paired with its key identifier."""

    ciphertext: bytes
    key_id: str


def _decode_key(raw_key: str) -> bytes:
    """Decode and validate a strict 32-byte base64-encoded AES-256-GCM key."""
    try:
        decoded = base64.b64decode(raw_key, validate=True)
    except Exception as exc:
        raise WebhookCryptoError("Encryption key must be valid base64.") from exc
    if len(decoded) != _KEY_BYTES:
        raise WebhookCryptoError(
            f"Encryption key must decode to exactly {_KEY_BYTES} bytes for AES-256-GCM."
        )
    return decoded


def encrypt_webhook_secret(
    plaintext: str,
    *,
    key_b64: str,
    key_id: str,
    associated_data: bytes | None = None,
) -> EncryptedWebhookSecret:
    """Encrypt a recoverable webhook signing secret using AES-256-GCM with a random 96-bit nonce."""
    if not plaintext:
        raise WebhookCryptoError("Webhook secret must not be empty.")
    if not key_id or len(key_id) > 32:
        raise WebhookCryptoError("key_id must be 1..32 characters.")

    key = _decode_key(key_b64)
    nonce = os.urandom(_NONCE_BYTES)
    aesgcm = AESGCM(key)
    ct = aesgcm.encrypt(nonce, plaintext.encode("utf-8"), associated_data)
    return EncryptedWebhookSecret(ciphertext=nonce + ct, key_id=key_id)


def decrypt_webhook_secret(
    ciphertext: bytes,
    *,
    key_id: str,
    current_key_b64: str,
    current_key_id: str,
    previous_key_b64: str | None = None,
    previous_key_id: str | None = None,
    associated_data: bytes | None = None,
) -> str:
    """Decrypt a webhook secret using the current key or optional previous rotation key."""
    if len(ciphertext) <= _NONCE_BYTES + _GCM_TAG_BYTES:
        raise WebhookCryptoError("Ciphertext is truncated or invalid.")

    if key_id == current_key_id:
        key_b64 = current_key_b64
    elif previous_key_b64 is not None and previous_key_id is not None and key_id == previous_key_id:
        key_b64 = previous_key_b64
    else:
        raise WebhookCryptoError(f"Unknown webhook encryption key_id: {key_id!r}.")

    key = _decode_key(key_b64)
    nonce = ciphertext[:_NONCE_BYTES]
    payload = ciphertext[_NONCE_BYTES:]
    aesgcm = AESGCM(key)
    try:
        plaintext = aesgcm.decrypt(nonce, payload, associated_data)
    except InvalidTag as exc:
        raise WebhookCryptoError(
            "Webhook secret authentication failed (invalid ciphertext)."
        ) from exc
    try:
        return plaintext.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WebhookCryptoError("Decrypted webhook secret is not valid UTF-8.") from exc


def compute_webhook_signature(secret: str, timestamp: int, raw_body: bytes) -> str:
    """Compute the X-AEGIS-Signature-256 header value: ``t=<unix_ts>,v1=<hex_sha256>``."""
    signed_payload = f"{timestamp}.".encode("ascii") + raw_body
    digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def _parse_signature_header(header_value: str) -> tuple[int, str] | None:
    """Strictly parse ``t=<unix_ts>,v1=<64 lowercase hex chars>``."""
    parts = header_value.split(",")
    if len(parts) != 2:
        return None
    t_part, v1_part = parts
    if not t_part.startswith("t=") or not v1_part.startswith("v1="):
        return None
    raw_ts = t_part[2:]
    raw_sig = v1_part[3:]
    if not raw_ts.isdigit():
        return None
    if not _HEX_SHA256_RE.match(raw_sig):
        return None
    return int(raw_ts), raw_sig


def verify_webhook_signature(
    secret: str,
    raw_body: bytes,
    header_value: str,
    *,
    now_ts: int | None = None,
    tolerance_seconds: int = DEFAULT_SIGNATURE_TOLERANCE_SECONDS,
) -> bool:
    """Verify an X-AEGIS-Signature-256 header with replay protection and constant-time compare."""
    if tolerance_seconds < 0:
        raise WebhookCryptoError("tolerance_seconds must be non-negative.")
    parsed = _parse_signature_header(header_value)
    if parsed is None:
        return False
    ts, provided_digest = parsed
    current_ts = int(time.time()) if now_ts is None else now_ts
    if abs(current_ts - ts) > tolerance_seconds:
        return False
    signed_payload = f"{ts}.".encode("ascii") + raw_body
    expected_digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected_digest, provided_digest)
