import { aegisFetch } from "@/lib/api/client";

export interface AlertRuleItem {
  id: string;
  organization_id: string;
  name: string;
  metric_type: "cost_budget_usd" | "error_rate" | "eval_score_drop" | "worker_stale";
  threshold: string;
  currency: string | null;
  window_mode: "rolling" | "utc_calendar_day" | "utc_calendar_month";
  window_minutes: number;
  evaluation_interval_seconds: number;
  cooldown_minutes: number;
  min_sample_size: number;
  webhook_url: string | null;
  has_webhook_secret: boolean;
  is_active: boolean;
  next_eval_at: string;
  created_at: string;
  updated_at: string;
}

export interface AlertEventItem {
  id: string;
  organization_id: string;
  rule_id: string | null;
  dedup_key: string;
  status: "firing" | "resolved";
  observed_value: string;
  threshold: string;
  currency: string | null;
  triggered_at: string;
  resolved_at: string | null;
  last_delivery_enqueued_at: string | null;
  last_delivery_succeeded_at: string | null;
}

export interface WebhookDeliveryItem {
  id: string;
  organization_id: string;
  event_id: string;
  notification_kind: "initial" | "reminder" | "resolved";
  idempotency_key: string;
  status: "pending" | "retrying" | "delivered" | "dead_letter";
  attempt_count: number;
  next_attempt_at: string;
  delivered_at: string | null;
  created_at: string;
}

export interface PaginatedList<T> {
  items: T[];
  total: number;
}

export async function getAlertRules(): Promise<PaginatedList<AlertRuleItem>> {
  return aegisFetch<PaginatedList<AlertRuleItem>>("/api/v1/alerts/rules");
}

export async function getAlertEvents(): Promise<PaginatedList<AlertEventItem>> {
  return aegisFetch<PaginatedList<AlertEventItem>>("/api/v1/alerts/events");
}

export async function getWebhookDeliveries(): Promise<PaginatedList<WebhookDeliveryItem>> {
  return aegisFetch<PaginatedList<WebhookDeliveryItem>>("/api/v1/alerts/deliveries");
}
