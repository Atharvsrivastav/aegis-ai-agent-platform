import { aegisFetch } from "@/lib/api/client";
import type { CostSummary } from "@/types/aegis";

export async function getCostSummary(filters: {
  provider?: string;
  agent_id?: string;
  start_date?: string;
  end_date?: string;
} = {}) {
  const params = new URLSearchParams();
  if (filters.provider) params.set("provider", filters.provider);
  if (filters.agent_id) params.set("agent_id", filters.agent_id);
  if (filters.start_date) params.set("start_date", filters.start_date);
  if (filters.end_date) params.set("end_date", filters.end_date);
  const qs = params.toString();
  return aegisFetch<CostSummary>(`/api/v1/observability/costs${qs ? `?${qs}` : ""}`);
}
