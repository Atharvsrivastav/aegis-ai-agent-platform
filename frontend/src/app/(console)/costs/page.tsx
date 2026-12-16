import type { Metadata } from "next";
import { Coins } from "lucide-react";
import { EmptyState, ErrorBanner } from "@/components/feedback/states";
import { MetricCard, PageHeader } from "@/components/layout/page-header";
import { getCostSummary } from "@/lib/api/costs.api";
import { listEvaluationRuns } from "@/lib/api/evaluations.api";
import { formatEstimatedCost, formatTokens } from "@/lib/utils";

export const metadata: Metadata = {
  title: "Cost Intelligence",
};

export default async function CostsPage() {
  const [costRes, evalRunsRes] = await Promise.all([
    getCostSummary().catch((e: Error) => e),
    listEvaluationRuns(50, 0).catch(() => null),
  ]);

  if (costRes instanceof Error) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Cost Intelligence"
          description="Currency-safe estimated token cost intelligence across providers, models, and pricing versions."
        />
        <ErrorBanner detail={costRes.message} />
      </div>
    );
  }

  const currencyTotals =
    costRes.totals_by_currency.length > 0
      ? costRes.totals_by_currency
          .map((c) => formatEstimatedCost(c.total_estimated_cost, c.currency))
          .join(" / ")
      : "Unpriced";

  return (
    <div className="space-y-6">
      <PageHeader
        title="Cost Intelligence"
        description="Estimated costs calculated from versioned ModelPricing rules. Never summed across distinct currencies; unpriced executions remain explicitly unpriced."
      />

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <MetricCard
          label="Estimated Totals (By Currency)"
          value={currencyTotals}
          sublabel="Estimated only — not provider billing"
        />
        <MetricCard
          label="Total Tokens"
          value={formatTokens(costRes.total_tokens)}
        />
        <MetricCard
          label="Priced Executions"
          value={String(costRes.priced_executions)}
        />
        <MetricCard
          label="Unpriced Executions"
          value={String(costRes.unpriced_executions)}
          sublabel="No active ModelPricing rule"
        />
      </div>

      {costRes.totals_by_currency.length > 0 ? (
        <section className="space-y-3">
          <h2 className="text-sm font-medium text-zinc-200">
            Currency Totals (Separated)
          </h2>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            {costRes.totals_by_currency.map((ccy) => (
              <div
                key={ccy.currency}
                className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4 text-xs"
              >
                <p className="font-mono text-zinc-400">{ccy.currency}</p>
                <p className="mt-1 font-mono text-base font-semibold text-zinc-100">
                  {formatEstimatedCost(ccy.total_estimated_cost, ccy.currency)}
                </p>
                <p className="mt-1 text-zinc-400">
                  {ccy.priced_successful_executions} priced successful · avg{" "}
                  {formatEstimatedCost(
                    ccy.cost_per_priced_successful_execution,
                    ccy.currency,
                  )}
                </p>
              </div>
            ))}
          </div>
        </section>
      ) : null}

      <section className="space-y-3">
        <h2 className="text-sm font-medium text-zinc-200">
          Provider & Model Breakdown
        </h2>
        {costRes.items.length > 0 ? (
          <div className="overflow-x-auto rounded-lg border border-zinc-800/90 bg-[#111114]">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-zinc-800 text-zinc-400">
                <tr>
                  <th className="px-4 py-2.5 font-medium">Provider / Model</th>
                  <th className="px-4 py-2.5 font-medium">Pricing Version</th>
                  <th className="px-4 py-2.5 font-medium">Runs (Priced)</th>
                  <th className="px-4 py-2.5 font-medium">Input / Output</th>
                  <th className="px-4 py-2.5 font-medium">Estimated Cost</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-800/60">
                {costRes.items.map((item) => (
                  <tr
                    key={`${item.provider}-${item.model}-${item.pricing_version ?? "none"}-${item.currency}`}
                  >
                    <td className="px-4 py-2.5 font-mono text-zinc-100">
                      {item.provider}/{item.model}
                    </td>
                    <td className="px-4 py-2.5 font-mono text-zinc-400">
                      {item.pricing_version ?? "Unpriced"}
                    </td>
                    <td className="px-4 py-2.5 font-mono text-zinc-300">
                      {item.run_count} ({item.priced_run_count})
                    </td>
                    <td className="px-4 py-2.5 font-mono text-zinc-300">
                      {formatTokens(item.input_tokens)} /{" "}
                      {formatTokens(item.output_tokens)}
                    </td>
                    <td className="px-4 py-2.5 font-mono text-zinc-200">
                      {formatEstimatedCost(
                        item.total_estimated_cost,
                        item.currency,
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState
            icon={Coins}
            title="No cost records yet"
            description="Execute agents to accumulate token usage and estimated cost records."
          />
        )}
      </section>

      {evalRunsRes && evalRunsRes.items.length > 0 ? (
        <section className="space-y-3">
          <h2 className="text-sm font-medium text-zinc-200">
            Recent Evaluation Suite Costs
          </h2>
          <div className="overflow-x-auto rounded-lg border border-zinc-800/90 bg-[#111114]">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-zinc-800 text-zinc-400">
                <tr>
                  <th className="px-4 py-2.5 font-medium">Evaluation Run</th>
                  <th className="px-4 py-2.5 font-medium">Tokens</th>
                  <th className="px-4 py-2.5 font-medium">Estimated Cost(s)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-800/60">
                {evalRunsRes.items.slice(0, 10).map((er) => (
                  <tr key={er.id}>
                    <td className="px-4 py-2.5 font-mono text-zinc-200">{er.id}</td>
                    <td className="px-4 py-2.5 font-mono text-zinc-300">
                      {formatTokens(er.total_tokens)}
                    </td>
                    <td className="px-4 py-2.5 font-mono text-zinc-300">
                      {er.costs_by_currency.length > 0
                        ? er.costs_by_currency
                            .map((c) =>
                              formatEstimatedCost(c.total_estimated_cost, c.currency),
                            )
                            .join(" / ")
                        : "Unpriced"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ) : null}
    </div>
  );
}
