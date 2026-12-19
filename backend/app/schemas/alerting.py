"""Pydantic v2 schemas for M9 alerting rules, events, and webhook deliveries."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MetricType = Literal["cost_budget_usd", "error_rate", "eval_score_drop", "worker_stale"]
WindowMode = Literal["rolling", "utc_calendar_day", "utc_calendar_month"]


class AlertRuleCreateRequest(BaseModel):
    """Request body for creating a tenant-scoped alert rule."""

    name: str = Field(min_length=1, max_length=120)
    metric_type: MetricType
    threshold: Decimal = Field(ge=0)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    window_mode: WindowMode = "rolling"
    window_minutes: int = Field(default=60, ge=1, le=44640)
    evaluation_interval_seconds: int = Field(default=300, ge=60, le=86400)
    cooldown_minutes: int = Field(default=60, ge=0, le=10080)
    min_sample_size: int = Field(default=10, ge=1, le=100000)
    webhook_url: str | None = Field(default=None, max_length=512)
    webhook_secret: str | None = Field(default=None, min_length=8, max_length=256)
    is_active: bool = True


class AlertRuleUpdateRequest(BaseModel):
    """Partial update request for an existing alert rule."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    threshold: Decimal | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    window_mode: WindowMode | None = None
    window_minutes: int | None = Field(default=None, ge=1, le=44640)
    evaluation_interval_seconds: int | None = Field(default=None, ge=60, le=86400)
    cooldown_minutes: int | None = Field(default=None, ge=0, le=10080)
    min_sample_size: int | None = Field(default=None, ge=1, le=100000)
    webhook_url: str | None = Field(default=None, max_length=512)
    webhook_secret: str | None = Field(default=None, min_length=8, max_length=256)
    is_active: bool | None = None


class AlertRuleResponse(BaseModel):
    """Public alert rule representation (never exposes secret material)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    metric_type: str
    threshold: Decimal
    currency: str | None
    window_mode: str
    window_minutes: int
    evaluation_interval_seconds: int
    cooldown_minutes: int
    min_sample_size: int
    webhook_url: str | None
    has_webhook_secret: bool
    is_active: bool
    next_eval_at: datetime
    created_at: datetime
    updated_at: datetime


class AlertRuleListResponse(BaseModel):
    items: list[AlertRuleResponse]
    total: int


class AlertEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    rule_id: uuid.UUID | None
    dedup_key: str
    status: str
    observed_value: Decimal
    threshold: Decimal
    currency: str | None
    triggered_at: datetime
    resolved_at: datetime | None
    last_delivery_enqueued_at: datetime | None
    last_delivery_succeeded_at: datetime | None


class AlertEventListResponse(BaseModel):
    items: list[AlertEventResponse]
    total: int


class WebhookDeliveryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    event_id: uuid.UUID
    notification_kind: str
    idempotency_key: str
    status: str
    attempt_count: int
    next_attempt_at: datetime
    delivered_at: datetime | None
    created_at: datetime


class WebhookDeliveryListResponse(BaseModel):
    items: list[WebhookDeliveryResponse]
    total: int
