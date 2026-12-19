"""Authenticated tenant-scoped alerting rules, events, and webhook deliveries API."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.dependencies import OrganizationContext, require_permission
from app.auth.permissions import Permission
from app.core.config import Settings, get_settings
from app.core.security import require_api_key
from app.core.webhook_crypto import WebhookCryptoError, encrypt_webhook_secret
from app.db.session import get_db
from app.models.alerting import AlertEvent, AlertRule, WebhookDelivery
from app.schemas.alerting import (
    AlertEventListResponse,
    AlertEventResponse,
    AlertRuleCreateRequest,
    AlertRuleListResponse,
    AlertRuleResponse,
    AlertRuleUpdateRequest,
    WebhookDeliveryListResponse,
    WebhookDeliveryResponse,
)
from app.services.audit_service import record_security_audit_event
from app.services.webhook_ssrf import WebhookSSRFError, parse_webhook_url

router = APIRouter(
    prefix="/api/v1/alerts",
    tags=["alerts"],
    dependencies=[Depends(require_api_key)],
)


def _to_rule_response(rule: AlertRule) -> AlertRuleResponse:
    return AlertRuleResponse(
        id=rule.id,
        organization_id=rule.organization_id,
        name=rule.name,
        metric_type=rule.metric_type,
        threshold=rule.threshold,
        currency=rule.currency,
        window_mode=rule.window_mode,
        window_minutes=rule.window_minutes,
        evaluation_interval_seconds=rule.evaluation_interval_seconds,
        cooldown_minutes=rule.cooldown_minutes,
        min_sample_size=rule.min_sample_size,
        webhook_url=rule.webhook_url,
        has_webhook_secret=rule.webhook_secret_ciphertext is not None,
        is_active=rule.is_active,
        next_eval_at=rule.next_eval_at,
        created_at=rule.created_at,
        updated_at=rule.updated_at,
    )


def _encrypt_secret_for_rule(
    secret: str, settings: Settings
) -> tuple[bytes, str]:
    if settings.webhook_encryption_key is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Webhook encryption key is not configured.",
        )
    try:
        env = encrypt_webhook_secret(
            secret,
            key_b64=settings.webhook_encryption_key.get_secret_value(),
            key_id=settings.webhook_encryption_key_id,
        )
    except WebhookCryptoError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return env.ciphertext, env.key_id


@router.get("/rules", response_model=AlertRuleListResponse)
def list_alert_rules(
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.ALERTS_READ))],
    db: Annotated[Session, Depends(get_db)],
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> AlertRuleListResponse:
    org_id = org_ctx.organization_id
    total: int = db.execute(
        select(func.count(AlertRule.id)).where(AlertRule.organization_id == org_id)
    ).scalar_one()
    rows = (
        db.execute(
            select(AlertRule)
            .where(AlertRule.organization_id == org_id)
            .order_by(AlertRule.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return AlertRuleListResponse(items=[_to_rule_response(r) for r in rows], total=total)


@router.post(
    "/rules",
    response_model=AlertRuleResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_alert_rule(
    body: AlertRuleCreateRequest,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.ALERTS_WRITE))],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AlertRuleResponse:
    if body.metric_type == "cost_budget_usd" and not body.currency:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="currency is required for cost_budget_usd alert rules.",
        )
    if body.webhook_url is not None:
        try:
            parse_webhook_url(body.webhook_url)
        except WebhookSSRFError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc

    ct: bytes | None = None
    key_id: str | None = None
    if body.webhook_secret is not None:
        ct, key_id = _encrypt_secret_for_rule(body.webhook_secret, settings)

    now = datetime.now(UTC)
    rule = AlertRule(
        organization_id=org_ctx.organization_id,
        name=body.name,
        metric_type=body.metric_type,
        threshold=body.threshold,
        currency=body.currency.upper() if body.currency else None,
        window_mode=body.window_mode,
        window_minutes=body.window_minutes,
        evaluation_interval_seconds=body.evaluation_interval_seconds,
        cooldown_minutes=body.cooldown_minutes,
        min_sample_size=body.min_sample_size,
        webhook_url=body.webhook_url,
        webhook_secret_ciphertext=ct,
        webhook_secret_key_id=key_id,
        is_active=body.is_active,
        next_eval_at=now,
        created_at=now,
        updated_at=now,
    )
    db.add(rule)
    db.flush()
    record_security_audit_event(
        db,
        organization_id=org_ctx.organization_id,
        event_type="alert_rule.created",
        actor_user_id=org_ctx.user_id,
        resource_type="alert_rule",
        resource_id=str(rule.id),
        safe_metadata={
            "metric_type": rule.metric_type,
            "has_webhook_secret": rule.webhook_secret_ciphertext is not None,
        },
        commit=False,
    )
    db.commit()
    db.refresh(rule)
    return _to_rule_response(rule)


@router.patch("/rules/{rule_id}", response_model=AlertRuleResponse)
def update_alert_rule(
    rule_id: uuid.UUID,
    body: AlertRuleUpdateRequest,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.ALERTS_WRITE))],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AlertRuleResponse:
    rule = db.execute(
        select(AlertRule).where(
            AlertRule.id == rule_id,
            AlertRule.organization_id == org_ctx.organization_id,
        )
    ).scalar_one_or_none()
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Alert rule not found.")

    if body.webhook_url is not None:
        try:
            parse_webhook_url(body.webhook_url)
        except WebhookSSRFError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
        rule.webhook_url = body.webhook_url

    if body.webhook_secret is not None:
        ct, key_id = _encrypt_secret_for_rule(body.webhook_secret, settings)
        rule.webhook_secret_ciphertext = ct
        rule.webhook_secret_key_id = key_id

    for field in (
        "name",
        "threshold",
        "window_mode",
        "window_minutes",
        "evaluation_interval_seconds",
        "cooldown_minutes",
        "min_sample_size",
        "is_active",
    ):
        val = getattr(body, field)
        if val is not None:
            setattr(rule, field, val)
    if body.currency is not None:
        rule.currency = body.currency.upper()

    now = datetime.now(UTC)
    rule.next_eval_at = now
    rule.updated_at = now
    record_security_audit_event(
        db,
        organization_id=org_ctx.organization_id,
        event_type="alert_rule.updated",
        actor_user_id=org_ctx.user_id,
        resource_type="alert_rule",
        resource_id=str(rule.id),
        safe_metadata={"is_active": rule.is_active},
        commit=False,
    )
    db.commit()
    db.refresh(rule)
    return _to_rule_response(rule)


@router.delete("/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_alert_rule(
    rule_id: uuid.UUID,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.ALERTS_WRITE))],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    rule = db.execute(
        select(AlertRule).where(
            AlertRule.id == rule_id,
            AlertRule.organization_id == org_ctx.organization_id,
        )
    ).scalar_one_or_none()
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Alert rule not found.")
    rule.is_active = False
    rule.updated_at = datetime.now(UTC)
    record_security_audit_event(
        db,
        organization_id=org_ctx.organization_id,
        event_type="alert_rule.deactivated",
        actor_user_id=org_ctx.user_id,
        resource_type="alert_rule",
        resource_id=str(rule.id),
        safe_metadata={},
        commit=False,
    )
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/events", response_model=AlertEventListResponse)
def list_alert_events(
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.ALERTS_READ))],
    db: Annotated[Session, Depends(get_db)],
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> AlertEventListResponse:
    org_id = org_ctx.organization_id
    stmt = select(AlertEvent).where(AlertEvent.organization_id == org_id)
    count_stmt = select(func.count(AlertEvent.id)).where(AlertEvent.organization_id == org_id)
    if status_filter is not None:
        stmt = stmt.where(AlertEvent.status == status_filter)
        count_stmt = count_stmt.where(AlertEvent.status == status_filter)
    total: int = db.execute(count_stmt).scalar_one()
    rows = (
        db.execute(stmt.order_by(AlertEvent.triggered_at.desc()).limit(limit).offset(offset))
        .scalars()
        .all()
    )
    return AlertEventListResponse(
        items=[AlertEventResponse.model_validate(r) for r in rows], total=total
    )


@router.get("/deliveries", response_model=WebhookDeliveryListResponse)
def list_webhook_deliveries(
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.ALERTS_READ))],
    db: Annotated[Session, Depends(get_db)],
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> WebhookDeliveryListResponse:
    org_id = org_ctx.organization_id
    stmt = select(WebhookDelivery).where(WebhookDelivery.organization_id == org_id)
    count_stmt = select(func.count(WebhookDelivery.id)).where(
        WebhookDelivery.organization_id == org_id
    )
    if status_filter is not None:
        stmt = stmt.where(WebhookDelivery.status == status_filter)
        count_stmt = count_stmt.where(WebhookDelivery.status == status_filter)
    total: int = db.execute(count_stmt).scalar_one()
    rows = (
        db.execute(stmt.order_by(WebhookDelivery.created_at.desc()).limit(limit).offset(offset))
        .scalars()
        .all()
    )
    return WebhookDeliveryListResponse(
        items=[WebhookDeliveryResponse.model_validate(r) for r in rows], total=total
    )
