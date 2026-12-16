import type { Metadata } from "next";
import Link from "next/link";
import { Workflow } from "lucide-react";
import { EmptyState, ErrorBanner } from "@/components/feedback/states";
import { MetricCard, PageHeader } from "@/components/layout/page-header";
import { StatusBadge } from "@/components/ui/status-badge";
import { getJobMetrics, listJobs } from "@/lib/api/jobs.api";
import { formatDateTime, formatDurationMs, truncateId } from "@/lib/utils";

export const metadata: Metadata = {
  title: "Jobs & Workers",
};

export default async function JobsPage({
  searchParams,
}: {
  searchParams: Promise<{ status?: string; job_type?: string }>;
}) {
  const sp = await searchParams;
  const [jobsRes, metricsRes] = await Promise.all([
    listJobs({
      status: sp.status || undefined,
      job_type: sp.job_type || undefined,
      limit: 50,
    }).catch((e: Error) => e),
    getJobMetrics().catch((e: Error) => e),
  ]);

  const metrics = metricsRes instanceof Error ? null : metricsRes;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Durable Jobs & Workers"
        description="PostgreSQL-backed job queue, lease ownership, retries, dead-letter queue, and worker fleet."
        actions={
          <Link
            href="/jobs/workers"
            className="rounded-md border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800"
          >
            Worker Fleet
          </Link>
        }
      />

      {metrics ? (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <MetricCard label="Queue Depth" value={String(metrics.queue_depth)} />
          <MetricCard label="Running" value={String(metrics.running)} />
          <MetricCard
            label="Dead-Letter"
            value={String(metrics.dead_letter)}
            sublabel={`Failed: ${metrics.failed}`}
          />
          <MetricCard
            label="Avg Wait / Exec"
            value={formatDurationMs(metrics.avg_queue_wait_ms)}
            sublabel={`Exec: ${formatDurationMs(metrics.avg_execution_duration_ms)}`}
          />
        </div>
      ) : null}

      <form
        method="GET"
        className="flex flex-wrap items-end gap-3 rounded-lg border border-zinc-800/90 bg-[#111114] p-3"
      >
        <div>
          <label className="block text-[11px] text-zinc-400">Status</label>
          <select
            aria-label="Filter by job status"
            name="status"
            defaultValue={sp.status ?? ""}
            className="mt-1 rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-200"
          >
            <option value="">All</option>
            <option value="queued">queued</option>
            <option value="scheduled">scheduled</option>
            <option value="running">running</option>
            <option value="retrying">retrying</option>
            <option value="succeeded">succeeded</option>
            <option value="failed">failed</option>
            <option value="cancelled">cancelled</option>
            <option value="dead_letter">dead_letter</option>
          </select>
        </div>
        <div>
          <label className="block text-[11px] text-zinc-400">Job Type</label>
          <select
            aria-label="Filter by job type"
            name="job_type"
            defaultValue={sp.job_type ?? ""}
            className="mt-1 rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-200"
          >
            <option value="">All</option>
            <option value="agent_execution">agent_execution</option>
            <option value="evaluation_execution">evaluation_execution</option>
          </select>
        </div>
        <button
          type="submit"
          className="rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
        >
          Filter
        </button>
        <Link
          href="/jobs?status=dead_letter"
          className="rounded border border-rose-800/60 bg-rose-950/20 px-3 py-1.5 text-xs text-rose-300 hover:bg-rose-950/40"
        >
          Dead-Letter Queue
        </Link>
      </form>

      {jobsRes instanceof Error ? (
        <ErrorBanner detail={jobsRes.message} />
      ) : jobsRes.items.length > 0 ? (
        <div className="overflow-x-auto rounded-lg border border-zinc-800/90 bg-[#111114]">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800 text-zinc-400">
              <tr>
                <th className="px-4 py-2.5 font-medium">Job ID</th>
                <th className="px-4 py-2.5 font-medium">Type</th>
                <th className="px-4 py-2.5 font-medium">Status</th>
                <th className="px-4 py-2.5 font-medium">Attempts</th>
                <th className="px-4 py-2.5 font-medium">Worker</th>
                <th className="px-4 py-2.5 font-medium">Error</th>
                <th className="px-4 py-2.5 font-medium">Created</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/60">
              {jobsRes.items.map((job) => (
                <tr key={job.id} className="hover:bg-zinc-900/50">
                  <td className="px-4 py-2.5 font-mono">
                    <Link
                      href={`/jobs/${job.id}`}
                      className="text-indigo-400 hover:underline"
                    >
                      {truncateId(job.id)}
                    </Link>
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-300">
                    {job.job_type}
                  </td>
                  <td className="px-4 py-2.5">
                    <StatusBadge status={job.status} />
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-300">
                    {job.attempts}/{job.max_attempts}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-400">
                    {job.worker_id ?? "—"}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-400">
                    {job.last_error_category ?? "—"}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-400">
                    {formatDateTime(job.created_at)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState
          icon={Workflow}
          title="No durable jobs found"
          description="Submit an agent or evaluation job from the Agents or Evaluation Studio views."
        />
      )}
    </div>
  );
}
