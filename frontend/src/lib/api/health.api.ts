import { aegisFetch, aegisHealthFetch } from "@/lib/api/client";
import type {
  HealthResponse,
  OrchestrationHealthResponse,
  ReadinessResponse,
} from "@/types/aegis";

export async function getApiHealth() {
  return aegisHealthFetch<HealthResponse>("/health");
}

export async function getApiReadiness() {
  return aegisHealthFetch<ReadinessResponse>("/ready");
}

export async function getOrchestrationHealth() {
  return aegisHealthFetch<OrchestrationHealthResponse>("/health/orchestration");
}

export async function getObservabilityHealth() {
  return aegisFetch<{
    status: string;
    traces_count: number;
    spans_count: number;
    active_pricing_rules: number;
    timestamp: string;
  }>("/api/v1/observability/health");
}
