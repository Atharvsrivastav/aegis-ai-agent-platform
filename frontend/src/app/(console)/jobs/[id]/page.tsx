import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { MetricCard, PageHeader } from "@/components/layout/page-header";
import { StatusBadge } from "@/components/ui/status-badge";
import { JobActionsClient } from "@/features/jobs/job-actions-client";
import { AegisApiError } from "@/lib/api/client";
import { getJob } from "@/lib/api/jobs.api";
import { requireOperatorSession } from "@/lib/auth/session";
import { formatDateTime, truncateId } from "@/lib/utils";

export const metadata: Metadata = {
  title: "Job Detail",
};

export default async function JobDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  const session = await requireOperatorSession();

  let job;
  try {
    job = await getJob(id);
  } catch (err) {
    if (err instanceof AegisApiError && err.status === 404) notFound();
    throw err;
  }

  const agentRunId =
    job.result_reference && typeof job.result_reference.agent_run_id === "string"
      ? job.result_reference.agent_run_id
      : null;
  const evalRunId =
    job.result_reference && typeof job.result_reference.evaluation_run_id === "string"
      ? job.result_reference.evaluation_run_id
      : null;

  return (
    <div className="space-y-6">
      <PageHeader
        title={`Job ${truncateId(job.id)}`}
        description={`${job.job_type} · Created ${formatDateTime(job.created_at)}`}
        actions={
          <div className="flex items-center gap-2">
            <StatusBadge status={job.status} />
            <JobActionsClient
              jobId={job.id}
              status={job.status}
              permissions={session.permissions}
            />
          </div>
        }
      />

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <MetricCard
          label="Attempts"
          value={`${job.attempts} / ${job.max_attempts}`}
          sublabel={`Priority: ${job.priority}`}
        />
        <MetricCard
          label="Worker Owner"
          value={job.worker_id ?? "Unassigned"}
          sublabel={
            job.lease_expires_at
              ? `Lease: ${formatDateTime(job.lease_expires_at)}`
              : "No active lease"
          }
        />
        <MetricCard
          label="Last Heartbeat"
          value={job.heartbeat_at ? formatDateTime(job.heartbeat_at) : "—"}
          sublabel={`Scheduled: ${formatDateTime(job.scheduled_at)}`}
        />
        <MetricCard
          label="Error Category"
          value={job.last_error_category ?? "None"}
          sublabel={job.cancel_requested ? "Cancellation requested" : undefined}
        />
      </div>

      {job.last_error_message ? (
        <div className="rounded-lg border border-rose-900/60 bg-rose-950/20 p-4 text-xs text-rose-200">
          {job.last_error_message}
        </div>
      ) : null}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
          <h2 className="mb-2 text-sm font-medium text-zinc-200">Result Reference</h2>
          <pre className="overflow-x-auto rounded border border-zinc-800 bg-[#09090b] p-3 font-mono text-xs text-zinc-200">
            {JSON.stringify(job.result_reference, null, 2)}
          </pre>
          <div className="mt-3 flex flex-wrap gap-2 text-xs">
            {agentRunId ? (
              <Link
                href={`/executions/${agentRunId}`}
                className="text-indigo-400 hover:underline"
              >
                Open AgentRun →
              </Link>
            ) : null}
            {evalRunId ? (
              <Link
                href={`/evaluations/runs/${evalRunId}`}
                className="text-indigo-400 hover:underline"
              >
                Open EvaluationRun →
              </Link>
            ) : null}
          </div>
        </div>

        <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
          <h2 className="mb-2 text-sm font-medium text-zinc-200">Job Payload</h2>
          <pre className="overflow-x-auto rounded border border-zinc-800 bg-[#09090b] p-3 font-mono text-xs text-zinc-300">
            {JSON.stringify(job.payload, null, 2)}
          </pre>
        </div>
      </div>
    </div>
  );
}
