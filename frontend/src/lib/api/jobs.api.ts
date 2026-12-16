import { aegisFetch } from "@/lib/api/client";
import type {
  ExecutionJob,
  JobMetrics,
  PaginatedResponse,
  WorkerFleet,
} from "@/types/aegis";

export async function submitJob(payload: {
  job_type: "agent_execution" | "evaluation_execution";
  payload: Record<string, unknown>;
  priority?: number;
  max_attempts?: number;
  scheduled_at?: string;
  idempotency_key?: string;
}) {
  return aegisFetch<{
    job_id: string;
    status: string;
    status_url: string;
    created_at: string;
  }>("/api/v1/jobs", {
    method: "POST",
    body: payload,
  });
}

export async function listJobs(filters: {
  status?: string;
  job_type?: string;
  limit?: number;
  offset?: number;
} = {}) {
  const params = new URLSearchParams();
  params.set("limit", String(filters.limit ?? 25));
  params.set("offset", String(filters.offset ?? 0));
  if (filters.status) params.set("status", filters.status);
  if (filters.job_type) params.set("job_type", filters.job_type);
  return aegisFetch<PaginatedResponse<ExecutionJob>>(
    `/api/v1/jobs?${params.toString()}`,
  );
}

export async function getJob(jobId: string) {
  return aegisFetch<ExecutionJob>(`/api/v1/jobs/${encodeURIComponent(jobId)}`);
}

export async function cancelJob(jobId: string) {
  return aegisFetch<ExecutionJob>(`/api/v1/jobs/${encodeURIComponent(jobId)}/cancel`, {
    method: "POST",
  });
}

export async function retryJob(jobId: string) {
  return aegisFetch<ExecutionJob>(`/api/v1/jobs/${encodeURIComponent(jobId)}/retry`, {
    method: "POST",
  });
}

export async function getJobMetrics() {
  return aegisFetch<JobMetrics>("/api/v1/jobs/metrics");
}

export async function getWorkerFleet(staleAfterSeconds = 45) {
  return aegisFetch<WorkerFleet>(
    `/api/v1/jobs/workers?stale_after_seconds=${staleAfterSeconds}`,
  );
}
