import { aegisFetch } from "@/lib/api/client";
import type {
  ProviderCatalogResponse,
  ProviderConnection,
  ProviderConnectionTestResponse,
} from "@/types/aegis";

export async function getProviderCatalog() {
  return aegisFetch<ProviderCatalogResponse>("/api/v1/providers/catalog");
}

export async function listProviderConnections() {
  return aegisFetch<{ items: ProviderConnection[]; total: number }>(
    "/api/v1/providers/connections",
  );
}

export async function createProviderConnection(payload: Record<string, unknown>) {
  return aegisFetch<ProviderConnection>("/api/v1/providers/connections", {
    method: "POST",
    body: payload,
  });
}

export async function updateProviderConnection(
  connectionId: string,
  payload: Record<string, unknown>,
) {
  return aegisFetch<ProviderConnection>(
    `/api/v1/providers/connections/${encodeURIComponent(connectionId)}`,
    {
      method: "PATCH",
      body: payload,
    },
  );
}

export async function revokeProviderConnection(connectionId: string) {
  return aegisFetch<ProviderConnection>(
    `/api/v1/providers/connections/${encodeURIComponent(connectionId)}/revoke`,
    { method: "POST" },
  );
}

export async function testProviderConnection(connectionId: string) {
  return aegisFetch<ProviderConnectionTestResponse>(
    `/api/v1/providers/connections/${encodeURIComponent(connectionId)}/test`,
    { method: "POST", timeoutMs: 20_000 },
  );
}

export async function deleteProviderConnection(connectionId: string) {
  return aegisFetch<void>(
    `/api/v1/providers/connections/${encodeURIComponent(connectionId)}`,
    { method: "DELETE" },
  );
}
