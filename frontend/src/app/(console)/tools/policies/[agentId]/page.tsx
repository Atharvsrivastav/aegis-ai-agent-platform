import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { PageHeader } from "@/components/layout/page-header";
import { ToolPolicyManagerClient } from "@/features/tools/tool-policy-manager-client";
import { getAgent } from "@/lib/api/agents.api";
import { AegisApiError } from "@/lib/api/client";
import { listAgentToolPolicies, listRegisteredTools } from "@/lib/api/tools.api";
import { requireOperatorSession } from "@/lib/auth/session";

export const metadata: Metadata = {
  title: "Agent Tool Policies",
};

export default async function AgentToolPoliciesPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const session = await requireOperatorSession();

  let agent;
  try {
    agent = await getAgent(agentId);
  } catch (err) {
    if (err instanceof AegisApiError && err.status === 404) notFound();
    throw err;
  }

  const [toolsRes, policiesRes] = await Promise.all([
    listRegisteredTools(),
    listAgentToolPolicies(agentId),
  ]);

  return (
    <div className="space-y-6">
      <PageHeader
        title={`Tool Policies — ${agent.name}`}
        description="Backend ToolGuard enforces default-deny unless an explicit active 'allow' policy exists."
      />
      <ToolPolicyManagerClient
        agentId={agent.id}
        tools={toolsRes.items}
        policies={policiesRes.items}
        permissions={session.permissions}
      />
    </div>
  );
}
