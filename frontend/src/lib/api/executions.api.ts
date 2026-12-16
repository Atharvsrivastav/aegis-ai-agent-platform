import { aegisFetch } from "@/lib/api/client";
import type {
  AgentRun,
  ExecutionTraceSummary,
  PaginatedResponse,
  ReliabilityMetrics,
} from "@/types/aegis";

export interface ExecutionListFilters {
  limit?: number;
  offset?: number;
  status?: string;
  agent_id?: string;
  provider?: string;
  start_date?: string;
  end_date?: string;
}

export async function listExecutions(filters: ExecutionListFilters = {}) {
  const params = new URLSearchParams();
  params.set("limit", String(filters.limit ?? 25));
  params.set("offset", String(filters.offset ?? 0));
  if (filters.status) params.set("status", filters.status);
  if (filters.agent_id) params.set("agent_id", filters.agent_id);
  if (filters.provider) params.set("provider", filters.provider);
  if (filters.start_date) params.set("start_date", filters.start_date);
  if (filters.end_date) params.set("end_date", filters.end_date);
  return aegisFetch<PaginatedResponse<ExecutionTraceSummary>>(
    `/api/v1/observability/runs?${params.toString()}`,
  );
}

export async function getAgentRunDetail(runId: string) {
  return aegisFetch<AgentRun>(`/api/v1/agents/runs/${encodeURIComponent(runId)}`);
}

export async function getObservabilityOverview() {
  return aegisFetch<ReliabilityMetrics>("/api/v1/observability/overview");
}
