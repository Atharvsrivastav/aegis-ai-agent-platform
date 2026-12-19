"""AES-256-GCM authenticated encryption for recoverable webhook signing secrets."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_NONCE_BYTES = 12
_KEY_BYTES = 32


class WebhookCryptoError(ValueError):
    """Raised when webhook secret encryption, decryption, or key validation fails."""


@dataclass(frozen=True)
class EncryptedWebhookSecret:
    """Ciphertext envelope (nonce || ciphertext || tag) paired with its key identifier."""

    ciphertext: bytes
    key_id: str


def _decode_key(raw_key: str) -> bytes:
    """Decode a 32-byte key from base64 (or derive a 32-byte key if 32 raw bytes aren't passed)."""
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
    if len(ciphertext) <= _NONCE_BYTES + 16:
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
    """Compute the X-AEGIS-Signature-256 header value for an outbound webhook payload."""
    signed_payload = f"{timestamp}.".encode("ascii") + raw_body
    digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def verify_webhook_signature(
    secret: str,
    timestamp: int,
    raw_body: bytes,
    header_value: str,
) -> bool:
    """Verify an X-AEGIS-Signature-256 header using constant-time comparison."""
    expected = compute_webhook_signature(secret, timestamp, raw_body)
    return hmac.compare_digest(expected, header_value)
