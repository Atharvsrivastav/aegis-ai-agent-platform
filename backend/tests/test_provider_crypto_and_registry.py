"""Unit tests for M10.1 provider credential crypto, redaction, and model registry."""

import base64
import os
import uuid

import pytest

from app.core.provider_crypto import (
    ProviderCryptoError,
    decrypt_provider_credentials,
    encrypt_provider_credentials,
    mask_secret_hint,
    redact_provider_secrets,
)
from app.runtime.provider_registry import (
    get_model_capability,
    get_provider_spec,
    list_provider_specs,
)


def _gen_key_b64() -> str:
    return base64.b64encode(os.urandom(32)).decode("ascii")


def test_encrypt_decrypt_provider_credentials_and_aad_binding() -> None:
    key_v1 = _gen_key_b64()
    key_v2 = _gen_key_b64()
    org_id = uuid.uuid4()
    conn_id = uuid.uuid4()
    other_org_id = uuid.uuid4()

    ct, key_id = encrypt_provider_credentials(
        {"api_key": "sk-test-secret-1234567890"},
        key_b64=key_v1,
        key_id="v1",
        organization_id=org_id,
        connection_id=conn_id,
    )
    assert key_id == "v1"
    assert b"sk-test-secret" not in ct

    decrypted = decrypt_provider_credentials(
        ct,
        key_id=key_id,
        current_key_b64=key_v1,
        current_key_id="v1",
        organization_id=org_id,
        connection_id=conn_id,
    )
    assert decrypted == {"api_key": "sk-test-secret-1234567890"}

    # Key rotation via previous_key_b64
    rotated = decrypt_provider_credentials(
        ct,
        key_id=key_id,
        current_key_b64=key_v2,
        current_key_id="v2",
        previous_key_b64=key_v1,
        previous_key_id="v1",
        organization_id=org_id,
        connection_id=conn_id,
    )
    assert rotated == {"api_key": "sk-test-secret-1234567890"}

    # Cross-org AAD mismatch must fail
    with pytest.raises(ProviderCryptoError):
        decrypt_provider_credentials(
            ct,
            key_id=key_id,
            current_key_b64=key_v1,
            current_key_id="v1",
            organization_id=other_org_id,
            connection_id=conn_id,
        )


def test_secret_masking_and_redaction() -> None:
    assert mask_secret_hint("sk-proj-abcdef1234") == "****1234"
    assert mask_secret_hint("abc") == "****"
    raw = "Auth failed for key sk-proj-secret12345678 and Bearer tok_987654321"
    redacted = redact_provider_secrets(raw, known_secrets=("sk-proj-secret12345678",))
    assert "sk-proj-secret12345678" not in redacted
    assert "tok_987654321" not in redacted
    assert "[REDACTED]" in redacted


def test_provider_registry_hides_test_in_staging_and_production() -> None:
    dev_ids = {s.id for s in list_provider_specs(environment="development")}
    assert "test" in dev_ids
    assert {
        "openai",
        "anthropic",
        "google",
        "nvidia",
        "openrouter",
        "groq",
        "together",
        "huggingface",
        "openai_compatible",
        "ollama",
        "azure_openai",
        "bedrock",
    }.issubset(dev_ids)

    for env in ("staging", "production"):
        prod_ids = {s.id for s in list_provider_specs(environment=env)}
        assert "test" not in prod_ids
        assert len(prod_ids) == 12

    assert get_provider_spec("google") is not None
    cap = get_model_capability("openai", "gpt-4o")
    assert cap is not None
    assert cap.context_window == 128_000
    assert cap.max_output_tokens == 16_384
