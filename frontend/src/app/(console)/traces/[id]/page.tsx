import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { MetricCard, PageHeader } from "@/components/layout/page-header";
import { StatusBadge } from "@/components/ui/status-badge";
import { TraceTreeViewer } from "@/features/observability/trace-tree-viewer";
import { AegisApiError } from "@/lib/api/client";
import { getTraceByTraceId } from "@/lib/api/traces.api";
import {
  formatDurationMs,
  formatEstimatedCost,
  formatTokens,
  truncateId,
} from "@/lib/utils";

export const metadata: Metadata = {
  title: "Trace Detail",
};

export default async function TraceDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;

  let trace;
  try {
    trace = await getTraceByTraceId(id);
  } catch (err) {
    if (err instanceof AegisApiError && err.status === 404) notFound();
    throw err;
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title={`Trace ${truncateId(trace.trace_id, 14)}`}
        description={`${trace.provider}/${trace.model} · Agent ${trace.agent_id}`}
        actions={
          <div className="flex items-center gap-2">
            <StatusBadge status={trace.status} />
            <Link
              href={`/executions/${trace.run_id}`}
              className="rounded-md border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800"
            >
              View AgentRun
            </Link>
          </div>
        }
      />

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <MetricCard label="Duration" value={formatDurationMs(trace.duration_ms)} />
        <MetricCard
          label="Tokens"
          value={formatTokens(trace.total_tokens)}
          sublabel={`${trace.input_tokens} in / ${trace.output_tokens} out`}
        />
        <MetricCard
          label="Estimated Cost"
          value={formatEstimatedCost(trace.total_estimated_cost, trace.currency)}
          sublabel={trace.pricing_version ? `Pricing ${trace.pricing_version}` : "No pricing rule"}
        />
        <MetricCard
          label="Error Category"
          value={trace.error_category ?? "None"}
          sublabel={`Retries: ${trace.retry_count}`}
        />
      </div>

      <TraceTreeViewer
        traceId={trace.trace_id}
        spans={trace.spans}
        totalDurationMs={trace.duration_ms}
      />
    </div>
  );
}
