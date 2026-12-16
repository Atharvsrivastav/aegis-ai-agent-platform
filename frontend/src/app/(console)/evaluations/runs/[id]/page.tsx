import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { MetricCard, PageHeader } from "@/components/layout/page-header";
import { StatusBadge } from "@/components/ui/status-badge";
import { AegisApiError } from "@/lib/api/client";
import { getEvaluationRunDetail } from "@/lib/api/evaluations.api";
import {
  formatDateTime,
  formatEstimatedCost,
  formatTokens,
  truncateId,
} from "@/lib/utils";

export const metadata: Metadata = {
  title: "Evaluation Run Detail",
};

export default async function EvaluationRunDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;

  let run;
  try {
    run = await getEvaluationRunDetail(id);
  } catch (err) {
    if (err instanceof AegisApiError && err.status === 404) notFound();
    throw err;
  }

  const costLabel =
    run.costs_by_currency.length > 0
      ? run.costs_by_currency
          .map((c) => formatEstimatedCost(c.total_estimated_cost, c.currency))
          .join(" / ")
      : "Unpriced";

  return (
    <div className="space-y-6">
      <PageHeader
        title={`Evaluation Run ${truncateId(run.id)}`}
        description={`Dataset v${run.dataset_version} · Agent ${run.agent_id} · Recoveries: ${run.recovery_count}`}
        actions={<StatusBadge status={run.status} />}
      />

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <MetricCard
          label="Pass Rate"
          value={`${(run.pass_rate * 100).toFixed(1)}%`}
          sublabel={`${run.passed_cases} passed · ${run.failed_cases} failed`}
        />
        <MetricCard
          label="Completed Cases"
          value={`${run.completed_cases} / ${run.total_cases}`}
          sublabel={`Recovery count: ${run.recovery_count}`}
        />
        <MetricCard
          label="Tokens Consumed"
          value={formatTokens(run.total_tokens)}
          sublabel={costLabel}
        />
        <MetricCard
          label="Suite Deadline"
          value={run.deadline_at ? formatDateTime(run.deadline_at) : "None"}
          sublabel={
            run.completed_at ? `Ended ${formatDateTime(run.completed_at)}` : "In progress"
          }
        />
      </div>

      {run.error_message ? (
        <div className="rounded-lg border border-amber-900/60 bg-amber-950/20 p-3 text-xs text-amber-200">
          {run.error_message}
        </div>
      ) : null}

      <div className="overflow-x-auto rounded-lg border border-zinc-800/90 bg-[#111114]">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-zinc-800 text-zinc-400">
            <tr>
              <th className="px-4 py-2.5 font-medium">Case ID</th>
              <th className="px-4 py-2.5 font-medium">Outcome</th>
              <th className="px-4 py-2.5 font-medium">Score</th>
              <th className="px-4 py-2.5 font-medium">Failure Category</th>
              <th className="px-4 py-2.5 font-medium">Execution / Trace</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-zinc-800/60">
            {run.results.map((res) => (
              <tr key={res.id} className="hover:bg-zinc-900/50">
                <td className="px-4 py-2.5 font-mono text-zinc-300">
                  {truncateId(res.case_id)}
                </td>
                <td className="px-4 py-2.5">
                  <StatusBadge status={res.passed ? "passed" : "failed"} />
                </td>
                <td className="px-4 py-2.5 font-mono text-zinc-300">
                  {res.score ?? "—"}
                </td>
                <td className="px-4 py-2.5 font-mono text-zinc-400">
                  {res.failure_category ?? "—"}
                </td>
                <td className="px-4 py-2.5 font-mono">
                  {res.agent_run_id ? (
                    <Link
                      href={`/executions/${res.agent_run_id}`}
                      className="text-indigo-400 hover:underline"
                    >
                      run:{truncateId(res.agent_run_id)}
                    </Link>
                  ) : (
                    <span className="text-zinc-400">not executed</span>
                  )}
                  {res.trace_id ? (
                    <Link
                      href={`/traces/${res.trace_id}`}
                      className="ml-3 text-zinc-400 hover:text-zinc-200 hover:underline"
                    >
                      trace:{truncateId(res.trace_id)}
                    </Link>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
