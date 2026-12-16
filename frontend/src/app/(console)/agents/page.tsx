import type { Metadata } from "next";
import { ErrorBanner } from "@/components/feedback/states";
import { PageHeader } from "@/components/layout/page-header";
import { AgentsRegistryClient } from "@/features/agents/agents-registry-client";
import { listAgents } from "@/lib/api/agents.api";

export const metadata: Metadata = {
  title: "Agents",
};

export default async function AgentsPage() {
  const result = await listAgents(100, 0).catch((e: Error) => e);

  return (
    <div>
      <PageHeader
        title="Agent Registry"
        description="Versioned agent definitions, model configurations, execution budgets, and tool policies."
      />
      {result instanceof Error ? (
        <ErrorBanner detail={result.message} />
      ) : (
        <AgentsRegistryClient initialAgents={result.items} />
      )}
    </div>
  );
}
