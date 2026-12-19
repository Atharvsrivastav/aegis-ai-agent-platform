"use client";

import { useEffect, useState } from "react";
import { ShieldAlert } from "lucide-react";
import type { SecurityAuditLogItem, SecurityAuditLogList } from "@/types/aegis";

const EVENT_TYPE_OPTIONS = [
  "",
  "auth.login.succeeded",
  "auth.register.succeeded",
  "auth.organization.switched",
  "auth.password.changed",
  "auth.logout.revoked",
  "organization.updated",
  "membership.added",
  "membership.updated",
  "membership.removed",
  "tool_policy.upserted",
  "tool_policy.deleted",
  "job.cancelled",
  "security.rate_limit_exceeded",
] as const;

interface SecurityAuditPanelProps {
  organizationId: string;
}

export function SecurityAuditPanel({ organizationId }: SecurityAuditPanelProps) {
  const [items, setItems] = useState<SecurityAuditLogItem[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const limit = 10;
  const [eventType, setEventType] = useState("");
  const [startAt, setStartAt] = useState("");
  const [endAt, setEndAt] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function fetchLogs() {
      try {
        const params = new URLSearchParams();
        params.set("limit", String(limit));
        params.set("offset", String(offset));
        if (eventType) params.set("event_type", eventType);
        if (startAt) params.set("start_at", new Date(startAt).toISOString());
        if (endAt) params.set("end_at", new Date(endAt).toISOString());

        const res = await fetch(`/api/console/organization/audit-logs?${params.toString()}`, {
          cache: "no-store",
        });
        const body = (await res.json()) as SecurityAuditLogList & { detail?: string };
        if (!res.ok) {
          throw new Error(body.detail ?? "Unable to load security audit logs.");
        }
        if (!cancelled) {
          setItems(body.items);
          setTotal(body.total);
          setError(null);
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Unable to load security audit logs.");
        }
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    }
    void fetchLogs();
    return () => {
      cancelled = true;
    };
  }, [limit, offset, eventType, startAt, endAt, organizationId]);

  return (
    <section className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldAlert className="h-4 w-4 text-indigo-400" />
          <h3 className="text-xs font-medium text-zinc-200">Security Audit Logs</h3>
        </div>
        <span className="font-mono text-[11px] text-zinc-400">
          {total} event{total === 1 ? "" : "s"}
        </span>
      </div>

      <div className="mt-3 flex flex-wrap items-end gap-2">
        <div>
          <label htmlFor="audit-event-filter" className="block text-[11px] text-zinc-400">
            Event Type
          </label>
          <select
            id="audit-event-filter"
            value={eventType}
            onChange={(e) => {
              setLoading(true);
              setOffset(0);
              setEventType(e.target.value);
            }}
            className="mt-1 rounded-md border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100 focus:border-indigo-500 focus:outline-none"
          >
            <option value="">All events</option>
            {EVENT_TYPE_OPTIONS.filter(Boolean).map((opt) => (
              <option key={opt} value={opt}>
                {opt}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label htmlFor="audit-start-filter" className="block text-[11px] text-zinc-400">
            Start Date
          </label>
          <input
            id="audit-start-filter"
            type="datetime-local"
            value={startAt}
            onChange={(e) => {
              setLoading(true);
              setOffset(0);
              setStartAt(e.target.value);
            }}
            className="mt-1 rounded-md border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100 focus:border-indigo-500 focus:outline-none"
          />
        </div>

        <div>
          <label htmlFor="audit-end-filter" className="block text-[11px] text-zinc-400">
            End Date
          </label>
          <input
            id="audit-end-filter"
            type="datetime-local"
            value={endAt}
            onChange={(e) => {
              setLoading(true);
              setOffset(0);
              setEndAt(e.target.value);
            }}
            className="mt-1 rounded-md border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100 focus:border-indigo-500 focus:outline-none"
          />
        </div>
      </div>

      {error ? (
        <p className="mt-3 rounded border border-red-900/60 bg-red-950/30 px-3 py-2 text-xs text-red-300">
          {error}
        </p>
      ) : loading ? (
        <p className="mt-3 text-xs text-zinc-400">Loading security audit events...</p>
      ) : items.length === 0 ? (
        <p className="mt-3 text-xs text-zinc-400">
          No security audit events match the selected filters.
        </p>
      ) : (
        <div className="mt-3 overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="border-b border-zinc-800 text-[11px] text-zinc-400">
                <th className="py-2 pr-3 font-medium">Timestamp</th>
                <th className="py-2 pr-3 font-medium">Event</th>
                <th className="py-2 pr-3 font-medium">Actor</th>
                <th className="py-2 pr-3 font-medium">Resource</th>
                <th className="py-2 font-medium">Metadata</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/70">
              {items.map((item) => (
                <tr key={item.id} className="text-zinc-200">
                  <td className="whitespace-nowrap py-2 pr-3 font-mono text-[11px] text-zinc-400">
                    {new Date(item.created_at).toLocaleString()}
                  </td>
                  <td className="py-2 pr-3 font-mono text-[11px] text-indigo-300">
                    {item.event_type}
                  </td>
                  <td className="py-2 pr-3 font-mono text-[11px] text-zinc-400">
                    {item.actor_user_id ? item.actor_user_id.slice(0, 8) : "system"}
                  </td>
                  <td className="py-2 pr-3 font-mono text-[11px] text-zinc-300">
                    {item.resource_type
                      ? `${item.resource_type}${item.resource_id ? `:${item.resource_id.slice(0, 12)}` : ""}`
                      : "—"}
                  </td>
                  <td className="py-2 font-mono text-[11px] text-zinc-400">
                    {Object.keys(item.safe_metadata).length > 0
                      ? JSON.stringify(item.safe_metadata)
                      : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="mt-3 flex items-center justify-between text-xs text-zinc-400">
        <span>
          Showing {total === 0 ? 0 : offset + 1}–{Math.min(offset + limit, total)} of {total}
        </span>
        <div className="flex gap-2">
          <button
            type="button"
            disabled={offset === 0 || loading}
            onClick={() => {
              setLoading(true);
              setOffset((prev) => Math.max(0, prev - limit));
            }}
            className="rounded border border-zinc-800 px-2.5 py-1 text-[11px] text-zinc-200 hover:bg-zinc-800 disabled:opacity-40"
          >
            Previous
          </button>
          <button
            type="button"
            disabled={offset + limit >= total || loading}
            onClick={() => {
              setLoading(true);
              setOffset((prev) => prev + limit);
            }}
            className="rounded border border-zinc-800 px-2.5 py-1 text-[11px] text-zinc-200 hover:bg-zinc-800 disabled:opacity-40"
          >
            Next
          </button>
        </div>
      </div>
    </section>
  );
}
