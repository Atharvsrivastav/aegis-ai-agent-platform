import type { Metadata } from "next";
import Link from "next/link";
import { Shield } from "lucide-react";
import { EmptyState, ErrorBanner } from "@/components/feedback/states";
import { PageHeader } from "@/components/layout/page-header";
import { StatusBadge } from "@/components/ui/status-badge";
import { listAgents } from "@/lib/api/agents.api";
import { listRegisteredTools, listToolAuditLogs } from "@/lib/api/tools.api";
import { formatDateTime, formatDurationMs, truncateId } from "@/lib/utils";

export const metadata: Metadata = {
  title: "Tool Security",
};

export default async function ToolsPage() {
  const [toolsRes, logsRes, agentsRes] = await Promise.all([
    listRegisteredTools().catch((e: Error) => e),
    listToolAuditLogs({ limit: 40 }).catch((e: Error) => e),
    listAgents(50, 0).catch(() => null),
  ]);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Tool Security & Guardrails"
        description="Default-deny built-in tool registry, per-agent permission policies, and immutable invocation audit logs."
      />

      {toolsRes instanceof Error ? (
        <ErrorBanner detail={toolsRes.message} />
      ) : (
        <section className="space-y-3">
          <h2 className="text-sm font-medium text-zinc-200">
            Registered Built-In Tools ({toolsRes.items.length})
          </h2>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {toolsRes.items.map((tool) => (
              <div
                key={tool.name}
                className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4"
              >
                <p className="font-mono text-sm font-medium text-indigo-300">
                  {tool.name}
                </p>
                <p className="mt-1 text-xs text-zinc-400">{tool.description}</p>
              </div>
            ))}
          </div>
        </section>
      )}

      {agentsRes && agentsRes.items.length > 0 ? (
        <section className="space-y-3">
          <h2 className="text-sm font-medium text-zinc-200">
            Agent Policy Management
          </h2>
          <div className="flex flex-wrap gap-2">
            {agentsRes.items.map((agent) => (
              <Link
                key={agent.id}
                href={`/tools/policies/${agent.id}`}
                className="rounded-md border border-zinc-800 bg-[#111114] px-3 py-1.5 text-xs text-zinc-200 hover:border-indigo-500/50 hover:text-indigo-300"
              >
                {agent.name}
              </Link>
            ))}
          </div>
        </section>
      ) : null}

      {logsRes instanceof Error ? (
        <ErrorBanner detail={logsRes.message} />
      ) : (
        <section className="space-y-3">
          <h2 className="text-sm font-medium text-zinc-200">Tool Audit Logs</h2>
          {logsRes.items.length > 0 ? (
            <div className="overflow-x-auto rounded-lg border border-zinc-800/90 bg-[#111114]">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-zinc-800 text-zinc-400">
                  <tr>
                    <th className="px-4 py-2.5 font-medium">Tool</th>
                    <th className="px-4 py-2.5 font-medium">Decision</th>
                    <th className="px-4 py-2.5 font-medium">Reason</th>
                    <th className="px-4 py-2.5 font-medium">Run</th>
                    <th className="px-4 py-2.5 font-medium">Duration</th>
                    <th className="px-4 py-2.5 font-medium">Timestamp</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-800/60">
                  {logsRes.items.map((log) => (
                    <tr key={log.id} className="hover:bg-zinc-900/50">
                      <td className="px-4 py-2.5 font-mono text-zinc-100">
                        {log.tool_name}
                      </td>
                      <td className="px-4 py-2.5">
                        <StatusBadge status={log.decision} />
                      </td>
                      <td className="px-4 py-2.5 text-zinc-300">{log.reason}</td>
                      <td className="px-4 py-2.5 font-mono">
                        <Link
                          href={`/executions/${log.run_id}`}
                          className="text-indigo-400 hover:underline"
                        >
                          {truncateId(log.run_id)}
                        </Link>
                      </td>
                      <td className="px-4 py-2.5 font-mono text-zinc-400">
                        {formatDurationMs(log.duration_ms)}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-zinc-400">
                        {formatDateTime(log.created_at)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState
              icon={Shield}
              title="No tool audit logs"
              description="Tool invocation decisions (allowed and denied) are logged here automatically."
            />
          )}
        </section>
      )}
    </div>
  );
}
