import type { Metadata } from "next";
import Link from "next/link";
import { GitBranch } from "lucide-react";
import { EmptyState, ErrorBanner } from "@/components/feedback/states";
import { PageHeader } from "@/components/layout/page-header";
import { StatusBadge } from "@/components/ui/status-badge";
import { listExecutions } from "@/lib/api/executions.api";
import {
  formatDateTime,
  formatDurationMs,
  formatTokens,
  truncateId,
} from "@/lib/utils";

export const metadata: Metadata = {
  title: "Traces",
};

export default async function TracesPage() {
  const res = await listExecutions({ limit: 50 }).catch((e: Error) => e);

  return (
    <div className="space-y-5">
      <PageHeader
        title="Trace Explorer"
        description="Inspect persisted execution traces, hierarchical spans, provider timings, and token usage."
      />

      {res instanceof Error ? (
        <ErrorBanner detail={res.message} />
      ) : res.items.length > 0 ? (
        <div className="overflow-x-auto rounded-lg border border-zinc-800/90 bg-[#111114]">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800 text-zinc-400">
              <tr>
                <th className="px-4 py-2.5 font-medium">Trace ID</th>
                <th className="px-4 py-2.5 font-medium">Status</th>
                <th className="px-4 py-2.5 font-medium">Provider / Model</th>
                <th className="px-4 py-2.5 font-medium">Duration</th>
                <th className="px-4 py-2.5 font-medium">Tokens</th>
                <th className="px-4 py-2.5 font-medium">Started</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/60">
              {res.items.map((item) => (
                <tr key={item.trace_id} className="hover:bg-zinc-900/50">
                  <td className="px-4 py-2.5 font-mono">
                    <Link
                      href={`/traces/${item.trace_id}`}
                      className="text-indigo-400 hover:underline"
                    >
                      {truncateId(item.trace_id, 14)}
                    </Link>
                  </td>
                  <td className="px-4 py-2.5">
                    <StatusBadge status={item.status} />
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
                    {formatDateTime(item.started_at)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState
          icon={GitBranch}
          title="No traces recorded"
          description="Execute an agent to generate persisted OpenTelemetry-compatible traces and spans."
        />
      )}
    </div>
  );
}
