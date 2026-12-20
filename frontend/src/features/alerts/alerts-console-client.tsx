"use client";

import { useState } from "react";
import { Bell, Plus, Trash2 } from "lucide-react";
import { StatusBadge } from "@/components/ui/status-badge";
import { AEGIS_PERMISSIONS, hasPermission } from "@/lib/auth/permissions";
import type {
  AlertEventItem,
  AlertRuleItem,
  WebhookDeliveryItem,
} from "@/lib/api/alerts.api";

interface AlertsConsoleClientProps {
  initialRules: AlertRuleItem[];
  initialEvents: AlertEventItem[];
  initialDeliveries: WebhookDeliveryItem[];
  permissions: string[];
}

export function AlertsConsoleClient({
  initialRules,
  initialEvents,
  initialDeliveries,
  permissions,
}: AlertsConsoleClientProps) {
  const canWrite = hasPermission(permissions, AEGIS_PERMISSIONS.ALERTS_WRITE);
  const [rules, setRules] = useState<AlertRuleItem[]>(initialRules);
  const [name, setName] = useState("");
  const [metricType, setMetricType] = useState<AlertRuleItem["metric_type"]>("cost_budget_usd");
  const [threshold, setThreshold] = useState("25.00");
  const [currency, setCurrency] = useState("USD");
  const [webhookUrl, setWebhookUrl] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleCreateRule(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const payload: Record<string, unknown> = {
        name: name.trim(),
        metric_type: metricType,
        threshold,
      };
      if (metricType === "cost_budget_usd") {
        payload.currency = currency.trim().toUpperCase();
      }
      if (webhookUrl.trim()) {
        payload.webhook_url = webhookUrl.trim();
      }
      const res = await fetch("/api/console/alerts/rules", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const body = (await res.json()) as AlertRuleItem & { detail?: string };
      if (!res.ok) {
        throw new Error(body.detail ?? "Unable to create alert rule.");
      }
      setRules((prev) => [body, ...prev]);
      setName("");
      setWebhookUrl("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to create alert rule.");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleDeactivate(ruleId: string) {
    setError(null);
    const res = await fetch(`/api/console/alerts/rules/${ruleId}`, { method: "DELETE" });
    if (!res.ok) {
      const body = (await res.json().catch(() => ({}))) as { detail?: string };
      setError(body.detail ?? "Unable to deactivate alert rule.");
      return;
    }
    setRules((prev) =>
      prev.map((r) => (r.id === ruleId ? { ...r, is_active: false } : r)),
    );
  }

  return (
    <div className="space-y-6">
      {error && (
        <p className="rounded border border-red-900/60 bg-red-950/30 px-3 py-2 text-xs text-red-300">
          {error}
        </p>
      )}

      {canWrite && (
        <form
          onSubmit={handleCreateRule}
          className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4"
        >
          <div className="flex items-center gap-2 text-xs font-medium text-zinc-200">
            <Plus className="h-4 w-4 text-indigo-400" />
            <span>Create Alert Rule</span>
          </div>
          <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
            <input
              required
              placeholder="Rule name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              className="rounded-md border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
            />
            <select
              value={metricType}
              onChange={(e) =>
                setMetricType(e.target.value as AlertRuleItem["metric_type"])
              }
              className="rounded-md border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
            >
              <option value="cost_budget_usd">Cost Budget</option>
              <option value="error_rate">Error Rate</option>
              <option value="eval_score_drop">Eval Score Drop</option>
              <option value="worker_stale">Stale Workers</option>
            </select>
            <input
              required
              placeholder="Threshold"
              value={threshold}
              onChange={(e) => setThreshold(e.target.value)}
              className="rounded-md border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
            />
            {metricType === "cost_budget_usd" ? (
              <input
                required
                maxLength={3}
                placeholder="USD"
                value={currency}
                onChange={(e) => setCurrency(e.target.value.toUpperCase())}
                className="rounded-md border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
              />
            ) : (
              <input
                placeholder="https://hooks.example.com/..."
                value={webhookUrl}
                onChange={(e) => setWebhookUrl(e.target.value)}
                className="rounded-md border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
              />
            )}
            <button
              type="submit"
              disabled={submitting}
              className="rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              {submitting ? "Creating..." : "Create Rule"}
            </button>
          </div>
        </form>
      )}

      <section className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
        <div className="flex items-center gap-2 text-xs font-medium text-zinc-200">
          <Bell className="h-4 w-4 text-indigo-400" />
          <span>Alert Rules ({rules.length})</span>
        </div>
        {rules.length === 0 ? (
          <p className="mt-3 text-xs text-zinc-400">No alert rules configured yet.</p>
        ) : (
          <div className="mt-3 overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-zinc-800 text-[11px] text-zinc-400">
                  <th className="py-2 pr-3 font-medium">Name</th>
                  <th className="py-2 pr-3 font-medium">Metric</th>
                  <th className="py-2 pr-3 font-medium">Threshold</th>
                  <th className="py-2 pr-3 font-medium">Window</th>
                  <th className="py-2 pr-3 font-medium">Status</th>
                  {canWrite && <th className="py-2 font-medium">Actions</th>}
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-800/70">
                {rules.map((r) => (
                  <tr key={r.id} className="text-zinc-200">
                    <td className="py-2 pr-3 font-medium">{r.name}</td>
                    <td className="py-2 pr-3 font-mono text-[11px] text-indigo-300">
                      {r.metric_type}
                    </td>
                    <td className="py-2 pr-3 font-mono text-[11px]">
                      {r.threshold} {r.currency ?? ""}
                    </td>
                    <td className="py-2 pr-3 font-mono text-[11px] text-zinc-400">
                      {r.window_mode} ({r.window_minutes}m)
                    </td>
                    <td className="py-2 pr-3">
                      <StatusBadge status={r.is_active ? "active" : "inactive"} />
                    </td>
                    {canWrite && (
                      <td className="py-2">
                        {r.is_active && (
                          <button
                            type="button"
                            onClick={() => void handleDeactivate(r.id)}
                            className="inline-flex items-center gap-1 rounded border border-zinc-800 px-2 py-1 text-[11px] text-zinc-300 hover:bg-zinc-800"
                          >
                            <Trash2 className="h-3 w-3" /> Deactivate
                          </button>
                        )}
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <section className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
          <h3 className="text-xs font-medium text-zinc-200">
            Recent Alert Events ({initialEvents.length})
          </h3>
          {initialEvents.length === 0 ? (
            <p className="mt-3 text-xs text-zinc-400">No alert events recorded.</p>
          ) : (
            <ul className="mt-3 divide-y divide-zinc-800/70 text-xs">
              {initialEvents.map((ev) => (
                <li key={ev.id} className="flex items-center justify-between py-2">
                  <span className="font-mono text-[11px] text-zinc-300">
                    {ev.observed_value} / {ev.threshold} {ev.currency ?? ""}
                  </span>
                  <StatusBadge status={ev.status} />
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
          <h3 className="text-xs font-medium text-zinc-200">
            Webhook Deliveries ({initialDeliveries.length})
          </h3>
          {initialDeliveries.length === 0 ? (
            <p className="mt-3 text-xs text-zinc-400">No webhook deliveries queued.</p>
          ) : (
            <ul className="mt-3 divide-y divide-zinc-800/70 text-xs">
              {initialDeliveries.map((d) => (
                <li key={d.id} className="flex items-center justify-between py-2">
                  <span className="font-mono text-[11px] text-zinc-300">
                    {d.notification_kind} (#{d.attempt_count})
                  </span>
                  <StatusBadge status={d.status} />
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </div>
  );
}
