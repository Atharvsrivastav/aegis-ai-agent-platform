import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { MetricCard, PageHeader } from "@/components/layout/page-header";
import { StatusBadge } from "@/components/ui/status-badge";
import { AegisApiError } from "@/lib/api/client";
import { getAgentRunDetail } from "@/lib/api/executions.api";
import { getTraceByRunId } from "@/lib/api/traces.api";
import {
  formatDateTime,
  formatDurationMs,
  formatEstimatedCost,
  formatTokens,
  truncateId,
} from "@/lib/utils";

export const metadata: Metadata = {
  title: "Execution Detail",
};

export default async function ExecutionDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;

  let run;
  try {
    run = await getAgentRunDetail(id);
  } catch (err) {
    if (err instanceof AegisApiError && err.status === 404) notFound();
    throw err;
  }

  const trace = await getTraceByRunId(id).catch(() => null);

  return (
    <div className="space-y-6">
      <PageHeader
        title={`Execution ${truncateId(run.id)}`}
        description={`Agent ${run.agent_id} · Created ${formatDateTime(run.created_at)}`}
        actions={
          <div className="flex items-center gap-2">
            <StatusBadge status={run.status} />
            {trace ? (
              <Link
                href={`/traces/${trace.trace_id}`}
                className="rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
              >
                Inspect Trace
              </Link>
            ) : null}
          </div>
        }
      />

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <MetricCard label="Status" value={run.status} />
        <MetricCard
          label="Duration"
          value={trace ? formatDurationMs(trace.duration_ms) : "Unknown"}
        />
        <MetricCard
          label="Tokens"
          value={formatTokens(run.token_usage?.total_tokens ?? trace?.total_tokens)}
          sublabel={
            run.token_usage
              ? `${run.token_usage.input_tokens} in / ${run.token_usage.output_tokens} out`
              : undefined
          }
        />
        <MetricCard
          label="Estimated Cost"
          value={formatEstimatedCost(
            trace?.total_estimated_cost ?? run.estimated_cost,
            trace?.currency ?? "USD",
          )}
        />
      </div>

      {run.error ? (
        <div className="rounded-lg border border-rose-900/60 bg-rose-950/20 p-4">
          <h2 className="text-sm font-medium text-rose-300">
            Failure Diagnostics ({run.error.category})
          </h2>
          <p className="mt-1 font-mono text-xs text-rose-200">{run.error.message}</p>
          <p className="mt-1 text-[11px] text-rose-300/70">
            Retryable: {run.error.retryable ? "yes" : "no"}
          </p>
        </div>
      ) : null}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
          <h2 className="mb-2 text-sm font-medium text-zinc-200">Input Summary</h2>
          <p className="text-xs text-zinc-400">Prompt</p>
          <pre className="mt-1 overflow-x-auto rounded border border-zinc-800 bg-[#09090b] p-3 font-mono text-xs text-zinc-200">
            {run.input.prompt}
          </pre>
          <p className="mt-3 text-xs text-zinc-400">Context Keys</p>
          <pre className="mt-1 overflow-x-auto rounded border border-zinc-800 bg-[#09090b] p-3 font-mono text-xs text-zinc-400">
            {JSON.stringify(Object.keys(run.input.context ?? {}), null, 2)}
          </pre>
        </div>

        <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
          <h2 className="mb-2 text-sm font-medium text-zinc-200">Structured Output</h2>
          {run.output ? (
            <pre className="overflow-x-auto rounded border border-zinc-800 bg-[#09090b] p-3 font-mono text-xs text-zinc-200">
              {JSON.stringify(run.output, null, 2)}
            </pre>
          ) : (
            <p className="text-xs text-zinc-400">
              No structured output produced for this execution.
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
