import type { Metadata } from "next";
import { ErrorBanner } from "@/components/feedback/states";
import { PageHeader } from "@/components/layout/page-header";
import { AgentsRegistryClient } from "@/features/agents/agents-registry-client";
import { listAgents } from "@/lib/api/agents.api";
import {
  getProviderCatalog,
  listProviderConnections,
} from "@/lib/api/providers.api";
import { requireOperatorSession } from "@/lib/auth/session";

export const metadata: Metadata = {
  title: "Agents",
};

export default async function AgentsPage() {
  const [session, result, catalogRes, connRes] = await Promise.all([
    requireOperatorSession(),
    listAgents(100, 0).catch((e: Error) => e),
    getProviderCatalog().catch(() => null),
    listProviderConnections().catch(() => null),
  ]);

  return (
    <div>
      <PageHeader
        title="Agent Registry"
        description="Registered agent definitions, provider connections, model capabilities, and tool policies."
      />
      {result instanceof Error ? (
        <ErrorBanner detail={result.message} />
      ) : (
        <AgentsRegistryClient
          initialAgents={result.items}
          catalog={catalogRes?.providers ?? []}
          connections={connRes?.items ?? []}
          permissions={session.permissions}
        />
      )}
    </div>
  );
}
