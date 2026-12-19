"""Unit tests for Milestone 9 Phase 9.1 webhook secret encryption and alerting ORM models."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.webhook_crypto import (
    WebhookCryptoError,
    compute_webhook_signature,
    decrypt_webhook_secret,
    encrypt_webhook_secret,
    verify_webhook_signature,
)
from app.db.base import Base
from app.models.alerting import (
    AlertEvent,
    AlertRule,
    WebhookDelivery,
    WebhookDeliveryAttempt,
)
from app.models.identity import Organization


def _gen_key_b64() -> str:
    return base64.b64encode(os.urandom(32)).decode("ascii")


def test_webhook_secret_encrypt_decrypt_roundtrip() -> None:
    key = _gen_key_b64()
    env = encrypt_webhook_secret("whsec_test_123", key_b64=key, key_id="v1")
    assert env.key_id == "v1"
    assert b"whsec_test_123" not in env.ciphertext

    plaintext = decrypt_webhook_secret(
        env.ciphertext,
        key_id=env.key_id,
        current_key_b64=key,
        current_key_id="v1",
    )
    assert plaintext == "whsec_test_123"


def test_webhook_secret_random_nonce_produces_unique_ciphertexts() -> None:
    key = _gen_key_b64()
    c1 = encrypt_webhook_secret("same-secret", key_b64=key, key_id="v1").ciphertext
    c2 = encrypt_webhook_secret("same-secret", key_b64=key, key_id="v1").ciphertext
    assert c1 != c2


def test_webhook_secret_rotation_with_previous_key() -> None:
    old_key = _gen_key_b64()
    new_key = _gen_key_b64()
    env = encrypt_webhook_secret("rotated-secret", key_b64=old_key, key_id="v1")

    decrypted = decrypt_webhook_secret(
        env.ciphertext,
        key_id=env.key_id,
        current_key_b64=new_key,
        current_key_id="v2",
        previous_key_b64=old_key,
        previous_key_id="v1",
    )
    assert decrypted == "rotated-secret"


def test_webhook_secret_tampered_ciphertext_fails() -> None:
    key = _gen_key_b64()
    env = encrypt_webhook_secret("secret", key_b64=key, key_id="v1")
    tampered = bytearray(env.ciphertext)
    tampered[-1] ^= 0xFF

    with pytest.raises(WebhookCryptoError, match="authentication failed"):
        decrypt_webhook_secret(
            bytes(tampered),
            key_id="v1",
            current_key_b64=key,
            current_key_id="v1",
        )


def test_webhook_secret_invalid_inputs_rejected() -> None:
    key = _gen_key_b64()
    with pytest.raises(WebhookCryptoError, match="must not be empty"):
        encrypt_webhook_secret("", key_b64=key, key_id="v1")
    with pytest.raises(WebhookCryptoError, match="32 bytes"):
        encrypt_webhook_secret("abc", key_b64=base64.b64encode(b"short").decode(), key_id="v1")
    with pytest.raises(WebhookCryptoError, match="truncated"):
        decrypt_webhook_secret(
            b"short", key_id="v1", current_key_b64=key, current_key_id="v1"
        )
    with pytest.raises(WebhookCryptoError, match="Unknown webhook encryption key_id"):
        env = encrypt_webhook_secret("abc", key_b64=key, key_id="v1")
        decrypt_webhook_secret(
            env.ciphertext, key_id="v9", current_key_b64=key, current_key_id="v1"
        )


def test_compute_webhook_signature_matches_hmac_sha256() -> None:
    body = b'{"event":"firing"}'
    ts = 1766190000
    sig = compute_webhook_signature("my-secret", ts, body)
    expected = hmac.new(b"my-secret", f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    assert sig == f"t={ts},v1={expected}"
    assert verify_webhook_signature("my-secret", ts, body, sig) is True
    assert verify_webhook_signature("wrong-secret", ts, body, sig) is False


def test_webhook_secret_associated_data_and_invalid_utf8() -> None:
    key = _gen_key_b64()
    aad = b"org:acme:rule:1"
    env = encrypt_webhook_secret("whsec_aad", key_b64=key, key_id="v1", associated_data=aad)
    assert (
        decrypt_webhook_secret(
            env.ciphertext,
            key_id="v1",
            current_key_b64=key,
            current_key_id="v1",
            associated_data=aad,
        )
        == "whsec_aad"
    )
    with pytest.raises(WebhookCryptoError, match="authentication failed"):
        decrypt_webhook_secret(
            env.ciphertext,
            key_id="v1",
            current_key_b64=key,
            current_key_id="v1",
            associated_data=b"org:other:rule:1",
        )


def test_alerting_models_constraints_and_deduplication() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine) as db:
        org = Organization(id=uuid.uuid4(), name="Acme", slug="acme")
        db.add(org)
        db.flush()

        rule = AlertRule(
            organization_id=org.id,
            name="Daily USD Budget",
            metric_type="cost_budget_usd",
            threshold=Decimal("50.000000"),
            currency="USD",
            window_mode="utc_calendar_day",
        )
        db.add(rule)
        db.flush()

        ev1 = AlertEvent(
            organization_id=org.id,
            rule_id=rule.id,
            dedup_key=f"{rule.id}:cost_budget_usd:global",
            status="firing",
            observed_value=Decimal("55.000000"),
            threshold=Decimal("50.000000"),
            currency="USD",
        )
        db.add(ev1)
        db.flush()

        ev_dup = AlertEvent(
            organization_id=org.id,
            rule_id=rule.id,
            dedup_key=f"{rule.id}:cost_budget_usd:global",
            status="firing",
            observed_value=Decimal("60.000000"),
            threshold=Decimal("50.000000"),
            currency="USD",
        )
        db.add(ev_dup)
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

    with Session(engine) as db:
        org = Organization(id=uuid.uuid4(), name="Beta", slug="beta")
        db.add(org)
        db.flush()
        ev = AlertEvent(
            organization_id=org.id,
            dedup_key="k1",
            status="firing",
            observed_value=Decimal("10"),
            threshold=Decimal("5"),
        )
        db.add(ev)
        db.flush()

        d1 = WebhookDelivery(
            organization_id=org.id,
            event_id=ev.id,
            notification_kind="initial",
            idempotency_key="ev1:initial",
        )
        db.add(d1)
        db.flush()

        attempt = WebhookDeliveryAttempt(
            organization_id=org.id,
            delivery_id=d1.id,
            attempt_number=1,
            http_status=503,
            error_code="http_5xx",
        )
        db.add(attempt)
        db.flush()
        assert attempt.to_safe_dict()["http_status"] == 503
