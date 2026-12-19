"""Unit tests for Milestone 9 Phase 9.1 webhook secret encryption and alerting ORM models."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import uuid
from decimal import Decimal

from typing import Any

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import Engine, create_engine, event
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


def _sqlite_engine() -> Engine:
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _enable_fks(dbapi_conn: Any, _record: Any) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    return engine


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


def test_webhook_secret_wrong_key_and_tampered_ciphertext_fail() -> None:
    key = _gen_key_b64()
    wrong_key = _gen_key_b64()
    env = encrypt_webhook_secret("secret", key_b64=key, key_id="v1")

    with pytest.raises(WebhookCryptoError, match="authentication failed"):
        decrypt_webhook_secret(
            env.ciphertext,
            key_id="v1",
            current_key_b64=wrong_key,
            current_key_id="v1",
        )

    tampered = bytearray(env.ciphertext)
    tampered[-1] ^= 0xFF
    with pytest.raises(WebhookCryptoError, match="authentication failed"):
        decrypt_webhook_secret(
            bytes(tampered),
            key_id="v1",
            current_key_b64=key,
            current_key_id="v1",
        )


def test_webhook_secret_associated_data_match_and_mismatch() -> None:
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


def test_webhook_secret_invalid_utf8_plaintext_rejected() -> None:
    raw_key = os.urandom(32)
    key_b64 = base64.b64encode(raw_key).decode("ascii")
    nonce = os.urandom(12)
    bad_utf8_ct = nonce + AESGCM(raw_key).encrypt(nonce, b"\xff\xfe\xfd", None)

    with pytest.raises(WebhookCryptoError, match="valid UTF-8"):
        decrypt_webhook_secret(
            bad_utf8_ct,
            key_id="v1",
            current_key_b64=key_b64,
            current_key_id="v1",
        )


def test_webhook_secret_invalid_inputs_rejected() -> None:
    key = _gen_key_b64()
    with pytest.raises(WebhookCryptoError, match="must not be empty"):
        encrypt_webhook_secret("", key_b64=key, key_id="v1")
    with pytest.raises(WebhookCryptoError, match="1..32"):
        encrypt_webhook_secret("abc", key_b64=key, key_id="")
    with pytest.raises(WebhookCryptoError, match="valid base64"):
        encrypt_webhook_secret("abc", key_b64="!!!not-base64!!!", key_id="v1")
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


def test_webhook_signature_compute_and_verify_with_replay_protection() -> None:
    body = b'{"event":"firing"}'
    ts = 1766190000
    sig = compute_webhook_signature("my-secret", ts, body)
    expected = hmac.new(b"my-secret", f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    assert sig == f"t={ts},v1={expected}"

    # Valid within tolerance and exact boundaries
    assert verify_webhook_signature("my-secret", body, sig, now_ts=ts, tolerance_seconds=300)
    assert verify_webhook_signature("my-secret", body, sig, now_ts=ts + 300, tolerance_seconds=300)
    assert verify_webhook_signature("my-secret", body, sig, now_ts=ts - 300, tolerance_seconds=300)

    # Expired / future outside tolerance
    assert not verify_webhook_signature(
        "my-secret", body, sig, now_ts=ts + 301, tolerance_seconds=300
    )
    assert not verify_webhook_signature(
        "my-secret", body, sig, now_ts=ts - 301, tolerance_seconds=300
    )

    # Wrong secret, modified body, modified timestamp
    assert not verify_webhook_signature("wrong-secret", body, sig, now_ts=ts)
    assert not verify_webhook_signature("my-secret", b'{"event":"resolved"}', sig, now_ts=ts)
    tampered_ts = f"t={ts + 1},v1={expected}"
    assert not verify_webhook_signature("my-secret", body, tampered_ts, now_ts=ts)

    # Malformed headers, invalid hex, invalid length, invalid timestamp
    assert not verify_webhook_signature("my-secret", body, "", now_ts=ts)
    assert not verify_webhook_signature("my-secret", body, "badheader", now_ts=ts)
    assert not verify_webhook_signature("my-secret", body, f"t={ts},v1=nothex", now_ts=ts)
    assert not verify_webhook_signature("my-secret", body, f"t=abc,v1={expected}", now_ts=ts)
    assert not verify_webhook_signature("my-secret", body, f"t={ts},v1={'a' * 63}", now_ts=ts)
    assert not verify_webhook_signature(
        "my-secret", body, f"t={ts},v1={expected.upper()}", now_ts=ts
    )

    with pytest.raises(WebhookCryptoError, match="non-negative"):
        verify_webhook_signature("my-secret", body, sig, now_ts=ts, tolerance_seconds=-1)


def test_alerting_models_tenant_scoped_dedup_and_constraints() -> None:
    engine = _sqlite_engine()

    with Session(engine) as db:
        org_a = Organization(id=uuid.uuid4(), name="Acme", slug="acme")
        org_b = Organization(id=uuid.uuid4(), name="Beta", slug="beta")
        db.add_all([org_a, org_b])
        db.flush()

        rule_a = AlertRule(
            organization_id=org_a.id,
            name="Daily USD Budget",
            metric_type="cost_budget_usd",
            threshold=Decimal("50.000000"),
            currency="USD",
            window_mode="utc_calendar_day",
        )
        db.add(rule_a)
        db.flush()

        # Same dedup_key in two DIFFERENT organizations is permitted
        ev_a = AlertEvent(
            organization_id=org_a.id,
            rule_id=rule_a.id,
            dedup_key="shared-dedup-key",
            status="firing",
            observed_value=Decimal("55.000000"),
            threshold=Decimal("50.000000"),
            currency="USD",
        )
        ev_b = AlertEvent(
            organization_id=org_b.id,
            dedup_key="shared-dedup-key",
            status="firing",
            observed_value=Decimal("10.000000"),
            threshold=Decimal("5.000000"),
        )
        db.add_all([ev_a, ev_b])
        db.flush()

        # Duplicate active dedup_key in SAME organization is rejected
        ev_dup = AlertEvent(
            organization_id=org_a.id,
            rule_id=rule_a.id,
            dedup_key="shared-dedup-key",
            status="firing",
            observed_value=Decimal("60.000000"),
            threshold=Decimal("50.000000"),
        )
        db.add(ev_dup)
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

    with Session(engine) as db:
        org_a = Organization(id=uuid.uuid4(), name="Gamma", slug="gamma")
        org_b = Organization(id=uuid.uuid4(), name="Delta", slug="delta")
        db.add_all([org_a, org_b])
        db.flush()

        rule_a = AlertRule(
            organization_id=org_a.id,
            name="Rule A",
            metric_type="error_rate",
            threshold=Decimal("0.1"),
        )
        db.add(rule_a)
        db.flush()

        # Cross-tenant composite FK rejected: org_b event cannot reference org_a rule
        cross_ev = AlertEvent(
            organization_id=org_b.id,
            rule_id=rule_a.id,
            dedup_key="cross",
            status="firing",
            observed_value=Decimal("0.2"),
            threshold=Decimal("0.1"),
        )
        db.add(cross_ev)
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

    with Session(engine) as db:
        org = Organization(id=uuid.uuid4(), name="Epsilon", slug="epsilon")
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
