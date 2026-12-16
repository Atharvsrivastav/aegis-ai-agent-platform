import type { Metadata } from "next";
import Link from "next/link";
import { Activity, AlertCircle, Cpu, Server } from "lucide-react";
import { ExecutionStatusChart } from "@/components/charts/execution-status-chart";
import { EmptyState, ErrorBanner } from "@/components/feedback/states";
import { MetricCard, PageHeader } from "@/components/layout/page-header";
import { StatusBadge } from "@/components/ui/status-badge";
import { listEvaluationRuns } from "@/lib/api/evaluations.api";
import { getObservabilityOverview, listExecutions } from "@/lib/api/executions.api";
import {
  getApiHealth,
  getApiReadiness,
  getOrchestrationHealth,
} from "@/lib/api/health.api";
import { getJobMetrics, getWorkerFleet } from "@/lib/api/jobs.api";
import {
  formatDateTime,
  formatDurationMs,
  formatEstimatedCost,
  formatTokens,
  truncateId,
} from "@/lib/utils";

export const metadata: Metadata = {
  title: "Overview",
};

export default async function OverviewPage() {
  const [
    healthRes,
    readyRes,
    orchRes,
    overviewRes,
    runsRes,
    jobMetricsRes,
    fleetRes,
    evalRunsRes,
  ] = await Promise.all([
    getApiHealth(),
    getApiReadiness(),
    getOrchestrationHealth(),
    getObservabilityOverview().catch((e: Error) => e),
    listExecutions({ limit: 8 }).catch((e: Error) => e),
    getJobMetrics().catch((e: Error) => e),
    getWorkerFleet().catch((e: Error) => e),
    listEvaluationRuns(5, 0).catch((e: Error) => e),
  ]);

  const overview = overviewRes instanceof Error ? null : overviewRes;
  const runs = runsRes instanceof Error ? null : runsRes;
  const jobMetrics = jobMetricsRes instanceof Error ? null : jobMetricsRes;
  const fleet = fleetRes instanceof Error ? null : fleetRes;
  const evalRuns = evalRunsRes instanceof Error ? null : evalRunsRes;

  const recentFailures = (runs?.items ?? []).filter((r) => r.status !== "completed");

  const chartData = overview
    ? [
        { label: "Succeeded", count: overview.successful_executions },
        { label: "Failed", count: overview.failed_executions },
        { label: "Timed Out", count: overview.timeout_count },
      ]
    : [];

  const costSummaryLabel =
    overview && overview.costs_by_currency.length > 0
      ? overview.costs_by_currency
          .map((c) => formatEstimatedCost(c.total_estimated_cost, c.currency))
          .join(" / ")
      : overview
        ? "Unpriced"
        : "Unavailable";

  return (
    <div className="space-y-6">
      <PageHeader
        title="Platform Overview"
        description="Live operational health, durable job queue state, agent execution telemetry, and worker liveness."
        actions={
          <Link
            href="/agents"
            className="rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
          >
            Manage Agents
          </Link>
        }
      />

      {!healthRes.ok ? (
        <ErrorBanner
          title="Backend API unreachable"
          detail={healthRes.error ?? `HTTP ${healthRes.status}`}
        />
      ) : null}

      {/* Health strip */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <div className="flex items-center justify-between rounded-lg border border-zinc-800/90 bg-[#111114] px-4 py-3">
          <div className="flex items-center gap-2.5">
            <Server className="h-4 w-4 text-zinc-400" />
            <div>
              <p className="text-xs font-medium text-zinc-200">API Liveness</p>
              <p className="text-[11px] text-zinc-400">/health</p>
            </div>
          </div>
          <StatusBadge status={healthRes.data?.status ?? "unavailable"} />
        </div>

        <div className="flex items-center justify-between rounded-lg border border-zinc-800/90 bg-[#111114] px-4 py-3">
          <div className="flex items-center gap-2.5">
            <Activity className="h-4 w-4 text-zinc-400" />
            <div>
              <p className="text-xs font-medium text-zinc-200">Database Readiness</p>
              <p className="text-[11px] text-zinc-400">/ready</p>
            </div>
          </div>
          <StatusBadge status={readyRes.data?.checks.database ?? "unavailable"} />
        </div>

        <div className="flex items-center justify-between rounded-lg border border-zinc-800/90 bg-[#111114] px-4 py-3">
          <div className="flex items-center gap-2.5">
            <Cpu className="h-4 w-4 text-zinc-400" />
            <div>
              <p className="text-xs font-medium text-zinc-200">Orchestration Fleet</p>
              <p className="text-[11px] text-zinc-400">
                {orchRes.data
                  ? `${orchRes.data.healthy_workers} healthy worker(s)`
                  : "/health/orchestration"}
              </p>
            </div>
          </div>
          <StatusBadge status={orchRes.data?.status ?? "unavailable"} />
        </div>
      </div>

      {/* Primary KPIs */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <MetricCard
          label="Agent Executions"
          value={overview ? String(overview.total_executions) : "Unavailable"}
          sublabel={
            overview
              ? `${(overview.success_rate * 100).toFixed(1)}% success rate`
              : "Observability unavailable"
          }
        />
        <MetricCard
          label="Queue Depth"
          value={jobMetrics ? String(jobMetrics.queue_depth) : "Unavailable"}
          sublabel={
            jobMetrics
              ? `${jobMetrics.running} running · ${jobMetrics.dead_letter} dead-letter`
              : "Job metrics unavailable"
          }
        />
        <MetricCard
          label="Tokens Consumed"
          value={overview ? formatTokens(overview.total_tokens) : "Unavailable"}
          sublabel={
            overview?.avg_tokens_per_execution != null
              ? `Avg ${overview.avg_tokens_per_execution.toFixed(0)} / run`
              : "No token average yet"
          }
        />
        <MetricCard
          label="Estimated Cost"
          value={costSummaryLabel}
          sublabel={
            overview
              ? `${overview.priced_executions} priced · ${overview.unpriced_executions} unpriced`
              : "Cost metrics unavailable"
          }
        />
      </div>

      {/* Activity + Queue/Worker summary */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4 lg:col-span-2">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-medium text-zinc-200">
              Execution Outcome Breakdown
            </h2>
            <Link
              href="/executions"
              className="text-xs text-indigo-400 hover:text-indigo-300"
            >
              View all executions
            </Link>
          </div>
          <ExecutionStatusChart data={chartData} />
        </div>

        <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-medium text-zinc-200">Queue & Workers</h2>
            <Link
              href="/jobs"
              className="text-xs text-indigo-400 hover:text-indigo-300"
            >
              Jobs console
            </Link>
          </div>
          {jobMetrics ? (
            <dl className="space-y-2 text-xs">
              <div className="flex justify-between">
                <dt className="text-zinc-400">Queued / Scheduled</dt>
                <dd className="font-mono text-zinc-200">
                  {jobMetrics.queued + jobMetrics.scheduled}
                </dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-zinc-400">Running</dt>
                <dd className="font-mono text-zinc-200">{jobMetrics.running}</dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-zinc-400">Retrying</dt>
                <dd className="font-mono text-zinc-200">{jobMetrics.retrying}</dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-zinc-400">Failed / Dead-Letter</dt>
                <dd className="font-mono text-rose-300">
                  {jobMetrics.failed} / {jobMetrics.dead_letter}
                </dd>
              </div>
              <div className="flex justify-between border-t border-zinc-800 pt-2">
                <dt className="text-zinc-400">Healthy Workers</dt>
                <dd className="font-mono text-zinc-200">
                  {fleet ? fleet.healthy_workers : "Unavailable"}
                </dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-zinc-400">Latest Evaluation Runs</dt>
                <dd className="font-mono text-zinc-200">
                  {evalRuns ? evalRuns.total : "Unavailable"}
                </dd>
              </div>
            </dl>
          ) : (
            <p className="text-xs text-zinc-400">Job queue metrics unavailable.</p>
          )}
        </div>
      </div>

      {/* Recent Executions + Recent Failures */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
          <h2 className="mb-3 text-sm font-medium text-zinc-200">Recent Executions</h2>
          {runs && runs.items.length > 0 ? (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-zinc-800 text-zinc-400">
                  <tr>
                    <th className="py-2 pr-3 font-medium">Run</th>
                    <th className="py-2 pr-3 font-medium">Status</th>
                    <th className="py-2 pr-3 font-medium">Model</th>
                    <th className="py-2 text-right font-medium">Duration</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-800/60">
                  {runs.items.map((item) => (
                    <tr key={item.id} className="hover:bg-zinc-900/50">
                      <td className="py-2 pr-3 font-mono">
                        <Link
                          href={`/executions/${item.run_id}`}
                          className="text-indigo-400 hover:underline"
                        >
                          {truncateId(item.run_id)}
                        </Link>
                      </td>
                      <td className="py-2 pr-3">
                        <StatusBadge status={item.status} />
                      </td>
                      <td className="py-2 pr-3 font-mono text-zinc-300">
                        {item.provider}/{item.model}
                      </td>
                      <td className="py-2 text-right font-mono text-zinc-400">
                        {formatDurationMs(item.duration_ms)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState
              icon={Activity}
              title="No executions yet"
              description="Run an agent from the Agents console to populate live traces."
            />
          )}
        </div>

        <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
          <h2 className="mb-3 text-sm font-medium text-zinc-200">Recent Failures</h2>
          {recentFailures.length > 0 ? (
            <div className="space-y-2">
              {recentFailures.map((fail) => (
                <Link
                  key={fail.id}
                  href={`/executions/${fail.run_id}`}
                  className="flex items-center justify-between rounded border border-zinc-800 bg-[#09090b] px-3 py-2 text-xs hover:border-zinc-700"
                >
                  <div>
                    <p className="font-mono text-zinc-200">
                      run:{truncateId(fail.run_id)} · {fail.error_category ?? "failed"}
                    </p>
                    <p className="text-[11px] text-zinc-400">
                      {formatDateTime(fail.created_at)}
                    </p>
                  </div>
                  <StatusBadge status={fail.status} />
                </Link>
              ))}
            </div>
          ) : (
            <EmptyState
              icon={AlertCircle}
              title="No recent failures"
              description="Recent traced executions completed without errors."
            />
          )}
        </div>
      </div>

      {/* Worker Status Table */}
      <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="text-sm font-medium text-zinc-200">Worker Fleet Status</h2>
          <Link
            href="/jobs/workers"
            className="text-xs text-indigo-400 hover:text-indigo-300"
          >
            Inspect workers
          </Link>
        </div>
        {fleet && fleet.workers.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-zinc-800 text-zinc-400">
                <tr>
                  <th className="py-2 pr-3 font-medium">Worker ID</th>
                  <th className="py-2 pr-3 font-medium">Status</th>
                  <th className="py-2 pr-3 font-medium">Active / Max</th>
                  <th className="py-2 font-medium">Last Heartbeat</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-800/60">
                {fleet.workers.map((w) => (
                  <tr key={w.worker_id}>
                    <td className="py-2 pr-3 font-mono text-zinc-200">{w.worker_id}</td>
                    <td className="py-2 pr-3">
                      <StatusBadge status={w.status} />
                    </td>
                    <td className="py-2 pr-3 font-mono text-zinc-300">
                      {w.active_jobs} / {w.max_concurrent_jobs}
                    </td>
                    <td className="py-2 font-mono text-zinc-400">
                      {formatDateTime(w.last_heartbeat_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState
            icon={Cpu}
            title="No worker heartbeats recorded"
            description="Start `uv run python -m app.orchestration.worker` to process durable background jobs."
          />
        )}
      </div>
    </div>
  );
}
