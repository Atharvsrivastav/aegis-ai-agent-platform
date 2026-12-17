import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { MetricCard, PageHeader } from "@/components/layout/page-header";
import { StatusBadge } from "@/components/ui/status-badge";
import { AgentActionsClient } from "@/features/agents/agent-actions-client";
import {
  getAgent,
  getAgentReliabilityMetrics,
  listAgentRuns,
} from "@/lib/api/agents.api";
import { AegisApiError } from "@/lib/api/client";
import { listAgentToolPolicies } from "@/lib/api/tools.api";
import { requireOperatorSession } from "@/lib/auth/session";
import {
  formatDateTime,
  formatDurationMs,
  formatTokens,
  truncateId,
} from "@/lib/utils";

export const metadata: Metadata = {
  title: "Agent Detail",
};

export default async function AgentDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  const session = await requireOperatorSession();

  let agent;
  try {
    agent = await getAgent(id);
  } catch (err) {
    if (err instanceof AegisApiError && err.status === 404) notFound();
    throw err;
  }

  const [runsRes, metricsRes, policiesRes] = await Promise.all([
    listAgentRuns(id, 20, 0).catch(() => null),
    getAgentReliabilityMetrics(id).catch(() => null),
    listAgentToolPolicies(id).catch(() => null),
  ]);

  return (
    <div className="space-y-6">
      <PageHeader
        title={agent.name}
        description={`${agent.model_provider}/${agent.model_name} · ID ${agent.id}`}
        actions={
          <Link
            href={`/tools/policies/${agent.id}`}
            className="rounded-md border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800"
          >
            Manage Tool Policies
          </Link>
        }
      />

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <MetricCard
          label="Total Executions"
          value={metricsRes ? String(metricsRes.total_executions) : "Unavailable"}
          sublabel={
            metricsRes
              ? `${(metricsRes.success_rate * 100).toFixed(1)}% success`
              : undefined
          }
        />
        <MetricCard
          label="P95 Latency"
          value={metricsRes ? formatDurationMs(metricsRes.p95_latency_ms) : "Unavailable"}
          sublabel={
            metricsRes ? `Avg ${formatDurationMs(metricsRes.avg_latency_ms)}` : undefined
          }
        />
        <MetricCard
          label="Tokens Consumed"
          value={metricsRes ? formatTokens(metricsRes.total_tokens) : "Unavailable"}
        />
        <MetricCard
          label="Tool Policies"
          value={policiesRes ? String(policiesRes.total) : "Unavailable"}
          sublabel="Default-deny when unconfigured"
        />
      </div>

      <AgentActionsClient agent={agent} permissions={session.permissions} />

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
          <h2 className="mb-3 text-sm font-medium text-zinc-200">Tool Permissions</h2>
          {policiesRes && policiesRes.items.length > 0 ? (
            <div className="space-y-2">
              {policiesRes.items.map((p) => (
                <div
                  key={p.id}
                  className="flex items-center justify-between rounded border border-zinc-800 bg-[#09090b] px-3 py-2 text-xs"
                >
                  <div>
                    <span className="font-mono text-zinc-100">{p.tool_name}</span>
                    <span className="ml-2 text-zinc-400">
                      max {p.max_calls_per_run} calls/run
                    </span>
                  </div>
                  <StatusBadge status={p.effect} />
                </div>
              ))}
            </div>
          ) : (
            <p className="text-xs text-zinc-400">
              No explicit tool policies configured (default-deny applies to all tools).
            </p>
          )}
        </div>

        <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
          <h2 className="mb-3 text-sm font-medium text-zinc-200">Recent Runs</h2>
          {runsRes && runsRes.items.length > 0 ? (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-zinc-800 text-zinc-400">
                  <tr>
                    <th className="py-2 pr-3 font-medium">Run ID</th>
                    <th className="py-2 pr-3 font-medium">Status</th>
                    <th className="py-2 pr-3 font-medium">Tokens</th>
                    <th className="py-2 font-medium">Created</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-800/60">
                  {runsRes.items.map((r) => (
                    <tr key={r.id}>
                      <td className="py-2 pr-3 font-mono">
                        <Link
                          href={`/executions/${r.id}`}
                          className="text-indigo-400 hover:underline"
                        >
                          {truncateId(r.id)}
                        </Link>
                      </td>
                      <td className="py-2 pr-3">
                        <StatusBadge status={r.status} />
                      </td>
                      <td className="py-2 pr-3 font-mono text-zinc-300">
                        {formatTokens(r.token_usage?.total_tokens)}
                      </td>
                      <td className="py-2 font-mono text-zinc-400">
                        {formatDateTime(r.created_at)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="text-xs text-zinc-400">No runs executed for this agent yet.</p>
          )}
        </div>
      </div>
    </div>
  );
}
