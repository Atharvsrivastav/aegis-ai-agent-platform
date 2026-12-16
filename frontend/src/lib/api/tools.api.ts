import { aegisFetch } from "@/lib/api/client";
import type {
  PaginatedResponse,
  ToolAuditLog,
  ToolPolicy,
  ToolSpec,
} from "@/types/aegis";

export async function listRegisteredTools() {
  return aegisFetch<{ items: ToolSpec[] }>("/api/v1/tools");
}

export async function listToolAuditLogs(filters: {
  limit?: number;
  offset?: number;
  tool_name?: string;
  decision?: string;
  agent_id?: string;
} = {}) {
  const params = new URLSearchParams();
  params.set("limit", String(filters.limit ?? 30));
  params.set("offset", String(filters.offset ?? 0));
  if (filters.tool_name) params.set("tool_name", filters.tool_name);
  if (filters.decision) params.set("decision", filters.decision);
  if (filters.agent_id) params.set("agent_id", filters.agent_id);
  return aegisFetch<PaginatedResponse<ToolAuditLog>>(
    `/api/v1/tools/audit-logs?${params.toString()}`,
  );
}

export async function listAgentToolPolicies(agentId: string) {
  return aegisFetch<{ items: ToolPolicy[]; total: number }>(
    `/api/v1/agents/${encodeURIComponent(agentId)}/tool-policies`,
  );
}

export async function upsertAgentToolPolicy(
  agentId: string,
  toolName: string,
  payload: Record<string, unknown>,
) {
  return aegisFetch<ToolPolicy>(
    `/api/v1/agents/${encodeURIComponent(agentId)}/tool-policies/${encodeURIComponent(toolName)}`,
    { method: "PUT", body: payload },
  );
}

export async function deleteAgentToolPolicy(agentId: string, toolName: string) {
  return aegisFetch<void>(
    `/api/v1/agents/${encodeURIComponent(agentId)}/tool-policies/${encodeURIComponent(toolName)}`,
    { method: "DELETE" },
  );
}
