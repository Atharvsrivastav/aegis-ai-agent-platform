import type { Metadata } from "next";
import Link from "next/link";
import { Activity } from "lucide-react";
import { EmptyState, ErrorBanner } from "@/components/feedback/states";
import { PageHeader } from "@/components/layout/page-header";
import { StatusBadge } from "@/components/ui/status-badge";
import { listAgents } from "@/lib/api/agents.api";
import { listExecutions } from "@/lib/api/executions.api";
import {
  formatDateTime,
  formatDurationMs,
  formatEstimatedCost,
  formatTokens,
  truncateId,
} from "@/lib/utils";

export const metadata: Metadata = {
  title: "Executions",
};

export default async function ExecutionsPage({
  searchParams,
}: {
  searchParams: Promise<{
    status?: string;
    agent_id?: string;
    provider?: string;
    start_date?: string;
    end_date?: string;
  }>;
}) {
  const sp = await searchParams;
  const [execRes, agentsRes] = await Promise.all([
    listExecutions({
      limit: 50,
      status: sp.status || undefined,
      agent_id: sp.agent_id || undefined,
      provider: sp.provider || undefined,
      start_date: sp.start_date || undefined,
      end_date: sp.end_date || undefined,
    }).catch((e: Error) => e),
    listAgents(100, 0).catch(() => null),
  ]);

  const agentMap = new Map(
    (agentsRes?.items ?? []).map((a) => [a.id, a.name]),
  );

  return (
    <div className="space-y-5">
      <PageHeader
        title="Execution Explorer"
        description="Inspect agent runs, latency, token usage, estimated costs, and failure diagnostics."
      />

      {/* Filter bar */}
      <form
        method="GET"
        className="flex flex-wrap items-end gap-3 rounded-lg border border-zinc-800/90 bg-[#111114] p-3"
      >
        <div>
          <label className="block text-[11px] text-zinc-400">Status</label>
          <select
            aria-label="Filter by status"
            name="status"
            defaultValue={sp.status ?? ""}
            className="mt-1 rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-200"
          >
            <option value="">All</option>
            <option value="completed">completed</option>
            <option value="failed">failed</option>
            <option value="timed_out">timed_out</option>
            <option value="running">running</option>
          </select>
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400">Agent</label>
          <select
            aria-label="Filter by agent"
            name="agent_id"
            defaultValue={sp.agent_id ?? ""}
            className="mt-1 rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-200"
          >
            <option value="">All agents</option>
            {(agentsRes?.items ?? []).map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400">Provider</label>
          <select
            aria-label="Filter by provider"
            name="provider"
            defaultValue={sp.provider ?? ""}
            className="mt-1 rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-200"
          >
            <option value="">All</option>
            <option value="test">test</option>
            <option value="openai">openai</option>
            <option value="anthropic">anthropic</option>
          </select>
        </div>
        <button
          type="submit"
          className="rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
        >
          Apply Filters
        </button>
        <Link
          href="/executions"
          className="rounded border border-zinc-700 px-3 py-1.5 text-xs text-zinc-300 hover:bg-zinc-900"
        >
          Reset
        </Link>
      </form>

      {execRes instanceof Error ? (
        <ErrorBanner detail={execRes.message} />
      ) : execRes.items.length > 0 ? (
        <div className="overflow-x-auto rounded-lg border border-zinc-800/90 bg-[#111114]">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800 text-zinc-400">
              <tr>
                <th className="px-4 py-2.5 font-medium">Run ID</th>
                <th className="px-4 py-2.5 font-medium">Status</th>
                <th className="px-4 py-2.5 font-medium">Agent</th>
                <th className="px-4 py-2.5 font-medium">Provider / Model</th>
                <th className="px-4 py-2.5 font-medium">Duration</th>
                <th className="px-4 py-2.5 font-medium">Tokens</th>
                <th className="px-4 py-2.5 font-medium">Est. Cost</th>
                <th className="px-4 py-2.5 font-medium">Created</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/60">
              {execRes.items.map((item) => (
                <tr key={item.id} className="hover:bg-zinc-900/50">
                  <td className="px-4 py-2.5 font-mono">
                    <Link
                      href={`/executions/${item.run_id}`}
                      className="text-indigo-400 hover:underline"
                    >
                      {truncateId(item.run_id)}
                    </Link>
                  </td>
                  <td className="px-4 py-2.5">
                    <StatusBadge status={item.status} />
                  </td>
                  <td className="px-4 py-2.5 text-zinc-200">
                    <Link
                      href={`/agents/${item.agent_id}`}
                      className="hover:underline"
                    >
                      {agentMap.get(item.agent_id) ?? truncateId(item.agent_id)}
                    </Link>
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-300">
                    {item.provider}/{item.model}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-400">
                    {formatDurationMs(item.duration_ms)}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-300">
                    {formatTokens(item.total_tokens)}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-400">
                    {formatEstimatedCost(item.total_estimated_cost, item.currency)}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-400">
                    {formatDateTime(item.created_at)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState
          icon={Activity}
          title="No executions match the current filters"
          description="Execute an agent synchronously or via a background job to inspect run telemetry."
        />
      )}
    </div>
  );
}
