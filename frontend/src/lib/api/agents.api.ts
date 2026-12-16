import { aegisFetch } from "@/lib/api/client";
import type {
  AgentDefinition,
  AgentRun,
  PaginatedResponse,
  ReliabilityMetrics,
} from "@/types/aegis";

export async function listAgents(limit = 50, offset = 0) {
  return aegisFetch<PaginatedResponse<AgentDefinition>>(
    `/api/v1/agents?limit=${limit}&offset=${offset}`,
  );
}

export async function getAgent(agentId: string) {
  return aegisFetch<AgentDefinition>(`/api/v1/agents/${encodeURIComponent(agentId)}`);
}

export async function createAgent(payload: Record<string, unknown>) {
  return aegisFetch<AgentDefinition>("/api/v1/agents", {
    method: "POST",
    body: payload,
  });
}

export async function updateAgent(agentId: string, payload: Record<string, unknown>) {
  return aegisFetch<AgentDefinition>(`/api/v1/agents/${encodeURIComponent(agentId)}`, {
    method: "PATCH",
    body: payload,
  });
}

export async function listAgentRuns(agentId: string, limit = 20, offset = 0) {
  return aegisFetch<PaginatedResponse<AgentRun>>(
    `/api/v1/agents/${encodeURIComponent(agentId)}/runs?limit=${limit}&offset=${offset}`,
  );
}

export async function executeAgentRunSync(payload: {
  agent_id: string;
  input: { prompt: string; context: Record<string, unknown> };
}) {
  return aegisFetch<AgentRun>("/api/v1/agents/runs", {
    method: "POST",
    body: payload,
    timeoutMs: 65_000,
  });
}

export async function getAgentReliabilityMetrics(agentId: string) {
  return aegisFetch<ReliabilityMetrics>(
    `/api/v1/observability/agents/${encodeURIComponent(agentId)}/metrics`,
  );
}
