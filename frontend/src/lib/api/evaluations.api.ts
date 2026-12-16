import { aegisFetch } from "@/lib/api/client";
import type {
  EvaluationCase,
  EvaluationDataset,
  EvaluationRunDetail,
  EvaluationRunSummary,
  PaginatedResponse,
} from "@/types/aegis";

export async function listDatasets(limit = 50, offset = 0) {
  return aegisFetch<PaginatedResponse<EvaluationDataset>>(
    `/api/v1/evaluations/datasets?limit=${limit}&offset=${offset}`,
  );
}

export async function getDataset(datasetId: string) {
  return aegisFetch<EvaluationDataset>(
    `/api/v1/evaluations/datasets/${encodeURIComponent(datasetId)}`,
  );
}

export async function createDataset(payload: { name: string; description?: string | null }) {
  return aegisFetch<EvaluationDataset>("/api/v1/evaluations/datasets", {
    method: "POST",
    body: payload,
  });
}

export async function listDatasetCases(datasetId: string, limit = 100, offset = 0) {
  return aegisFetch<PaginatedResponse<EvaluationCase>>(
    `/api/v1/evaluations/datasets/${encodeURIComponent(datasetId)}/cases?limit=${limit}&offset=${offset}`,
  );
}

export async function addDatasetCase(datasetId: string, payload: Record<string, unknown>) {
  return aegisFetch<EvaluationCase>(
    `/api/v1/evaluations/datasets/${encodeURIComponent(datasetId)}/cases`,
    { method: "POST", body: payload },
  );
}

export async function listEvaluationRuns(limit = 25, offset = 0) {
  return aegisFetch<PaginatedResponse<EvaluationRunSummary>>(
    `/api/v1/evaluations/runs?limit=${limit}&offset=${offset}`,
  );
}

export async function getEvaluationRunDetail(runId: string) {
  return aegisFetch<EvaluationRunDetail>(
    `/api/v1/evaluations/runs/${encodeURIComponent(runId)}`,
  );
}

export async function recoverEvaluationRun(runId: string, staleAfterSeconds = 300) {
  return aegisFetch<EvaluationRunDetail>(
    `/api/v1/evaluations/runs/${encodeURIComponent(runId)}/recover?stale_after_seconds=${staleAfterSeconds}`,
    { method: "POST" },
  );
}
