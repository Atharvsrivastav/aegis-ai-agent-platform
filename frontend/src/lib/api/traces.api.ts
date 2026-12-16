import { aegisFetch } from "@/lib/api/client";
import type { ExecutionTraceDetail } from "@/types/aegis";

export async function getTraceByTraceId(traceId: string) {
  return aegisFetch<ExecutionTraceDetail>(
    `/api/v1/observability/traces/${encodeURIComponent(traceId)}`,
  );
}

export async function getTraceByRunId(runId: string) {
  return aegisFetch<ExecutionTraceDetail>(
    `/api/v1/observability/runs/${encodeURIComponent(runId)}`,
  );
}
