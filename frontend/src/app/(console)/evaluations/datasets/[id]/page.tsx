import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { PageHeader } from "@/components/layout/page-header";
import { StatusBadge } from "@/components/ui/status-badge";
import { DatasetActionsClient } from "@/features/evaluations/dataset-actions-client";
import { listAgents } from "@/lib/api/agents.api";
import { AegisApiError } from "@/lib/api/client";
import { getDataset, listDatasetCases } from "@/lib/api/evaluations.api";

export const metadata: Metadata = {
  title: "Dataset Detail",
};

export default async function DatasetDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;

  let dataset;
  try {
    dataset = await getDataset(id);
  } catch (err) {
    if (err instanceof AegisApiError && err.status === 404) notFound();
    throw err;
  }

  const [casesRes, agentsRes] = await Promise.all([
    listDatasetCases(id, 100, 0),
    listAgents(100, 0),
  ]);

  return (
    <div className="space-y-6">
      <PageHeader
        title={`${dataset.name} (v${dataset.version})`}
        description={dataset.description ?? `Dataset ID ${dataset.id}`}
        actions={<StatusBadge status={dataset.is_immutable ? "immutable" : "mutable"} />}
      />

      <DatasetActionsClient
        datasetId={dataset.id}
        isImmutable={dataset.is_immutable}
        agents={agentsRes.items}
      />

      <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
        <h2 className="mb-3 text-sm font-medium text-zinc-200">
          Test Cases ({casesRes.total})
        </h2>
        <div className="space-y-3">
          {casesRes.items.map((c) => (
            <div
              key={c.id}
              className="rounded border border-zinc-800 bg-[#09090b] p-3 text-xs"
            >
              <div className="flex items-center justify-between">
                <span className="font-mono font-medium text-indigo-300">
                  {c.case_key}
                </span>
                <span className="font-mono text-[11px] text-zinc-500">{c.id}</span>
              </div>
              <p className="mt-1.5 text-zinc-200">{c.input_prompt}</p>
              <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
                <pre className="overflow-x-auto rounded border border-zinc-800/80 bg-[#111114] p-2 font-mono text-[11px] text-zinc-400">
                  assertions: {JSON.stringify(c.assertions)}
                </pre>
                <pre className="overflow-x-auto rounded border border-zinc-800/80 bg-[#111114] p-2 font-mono text-[11px] text-zinc-400">
                  expected: {JSON.stringify(c.expected_output)}
                </pre>
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
