import type { Metadata } from "next";
import Link from "next/link";
import { FlaskConical } from "lucide-react";
import { EmptyState, ErrorBanner } from "@/components/feedback/states";
import { PageHeader } from "@/components/layout/page-header";
import { StatusBadge } from "@/components/ui/status-badge";
import { CreateDatasetForm } from "@/features/evaluations/create-dataset-form";
import { listDatasets, listEvaluationRuns } from "@/lib/api/evaluations.api";
import { requireOperatorSession } from "@/lib/auth/session";
import { formatDateTime, formatTokens, truncateId } from "@/lib/utils";

export const metadata: Metadata = {
  title: "Evaluations",
};

export default async function EvaluationsPage() {
  const [session, datasetsRes, runsRes] = await Promise.all([
    requireOperatorSession(),
    listDatasets(50, 0).catch((e: Error) => e),
    listEvaluationRuns(25, 0).catch((e: Error) => e),
  ]);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Evaluation Studio"
        description="Versioned evaluation datasets, isolated test cases, durable suite runs, and failure taxonomy."
        actions={<CreateDatasetForm permissions={session.permissions} />}
      />

      {datasetsRes instanceof Error ? (
        <ErrorBanner detail={datasetsRes.message} />
      ) : (
        <section className="space-y-3">
          <h2 className="text-sm font-medium text-zinc-200">Datasets</h2>
          {datasetsRes.items.length > 0 ? (
            <div className="overflow-x-auto rounded-lg border border-zinc-800/90 bg-[#111114]">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-zinc-800 text-zinc-400">
                  <tr>
                    <th className="px-4 py-2.5 font-medium">Name</th>
                    <th className="px-4 py-2.5 font-medium">Version</th>
                    <th className="px-4 py-2.5 font-medium">Cases</th>
                    <th className="px-4 py-2.5 font-medium">Mutability</th>
                    <th className="px-4 py-2.5 font-medium">Created</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-800/60">
                  {datasetsRes.items.map((ds) => (
                    <tr key={ds.id} className="hover:bg-zinc-900/50">
                      <td className="px-4 py-2.5">
                        <Link
                          href={`/evaluations/datasets/${ds.id}`}
                          className="font-medium text-indigo-400 hover:underline"
                        >
                          {ds.name}
                        </Link>
                      </td>
                      <td className="px-4 py-2.5 font-mono text-zinc-300">
                        v{ds.version}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-zinc-300">
                        {ds.case_count}
                      </td>
                      <td className="px-4 py-2.5">
                        <StatusBadge status={ds.is_immutable ? "immutable" : "mutable"} />
                      </td>
                      <td className="px-4 py-2.5 font-mono text-zinc-400">
                        {formatDateTime(ds.created_at)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState
              icon={FlaskConical}
              title="No evaluation datasets"
              description="Create a dataset to define test cases and run reproducible agent evaluations."
            />
          )}
        </section>
      )}

      {runsRes instanceof Error ? (
        <ErrorBanner detail={runsRes.message} />
      ) : (
        <section className="space-y-3">
          <h2 className="text-sm font-medium text-zinc-200">Evaluation Runs</h2>
          {runsRes.items.length > 0 ? (
            <div className="overflow-x-auto rounded-lg border border-zinc-800/90 bg-[#111114]">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-zinc-800 text-zinc-400">
                  <tr>
                    <th className="px-4 py-2.5 font-medium">Run ID</th>
                    <th className="px-4 py-2.5 font-medium">Status</th>
                    <th className="px-4 py-2.5 font-medium">Progress</th>
                    <th className="px-4 py-2.5 font-medium">Pass Rate</th>
                    <th className="px-4 py-2.5 font-medium">Tokens</th>
                    <th className="px-4 py-2.5 font-medium">Recoveries</th>
                    <th className="px-4 py-2.5 font-medium">Created</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-800/60">
                  {runsRes.items.map((run) => (
                    <tr key={run.id} className="hover:bg-zinc-900/50">
                      <td className="px-4 py-2.5 font-mono">
                        <Link
                          href={`/evaluations/runs/${run.id}`}
                          className="text-indigo-400 hover:underline"
                        >
                          {truncateId(run.id)}
                        </Link>
                      </td>
                      <td className="px-4 py-2.5">
                        <StatusBadge status={run.status} />
                      </td>
                      <td className="px-4 py-2.5 font-mono text-zinc-300">
                        {run.completed_cases}/{run.total_cases}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-zinc-200">
                        {(run.pass_rate * 100).toFixed(1)}%
                      </td>
                      <td className="px-4 py-2.5 font-mono text-zinc-300">
                        {formatTokens(run.total_tokens)}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-zinc-400">
                        {run.recovery_count}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-zinc-400">
                        {formatDateTime(run.created_at)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState
              icon={FlaskConical}
              title="No evaluation runs yet"
              description="Open a dataset and enqueue an evaluation job to measure agent reliability."
            />
          )}
        </section>
      )}
    </div>
  );
}
