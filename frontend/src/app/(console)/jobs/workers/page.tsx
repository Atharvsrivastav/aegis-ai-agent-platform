import type { Metadata } from "next";
import { Cpu } from "lucide-react";
import { EmptyState, ErrorBanner } from "@/components/feedback/states";
import { MetricCard, PageHeader } from "@/components/layout/page-header";
import { StatusBadge } from "@/components/ui/status-badge";
import { getWorkerFleet } from "@/lib/api/jobs.api";
import { formatDateTime } from "@/lib/utils";

export const metadata: Metadata = {
  title: "Worker Fleet",
};

function getCurrentTimestampMs(): number {
  return Date.now();
}

export default async function WorkersPage() {
  const fleetRes = await getWorkerFleet(45).catch((e: Error) => e);
  const nowMs = getCurrentTimestampMs();

  return (
    <div className="space-y-6">
      <PageHeader
        title="Worker Fleet"
        description="Live worker heartbeats from worker_heartbeats; heartbeats older than stale_after_seconds are marked stale."
      />

      {fleetRes instanceof Error ? (
        <ErrorBanner detail={fleetRes.message} />
      ) : (
        <>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            <MetricCard
              label="Healthy Workers"
              value={String(fleetRes.healthy_workers)}
              sublabel={`Stale window: ${fleetRes.stale_after_seconds}s`}
            />
            <MetricCard
              label="Registered Rows"
              value={String(fleetRes.workers.length)}
            />
            <MetricCard
              label="Total Active Jobs"
              value={String(
                fleetRes.workers.reduce((acc, w) => acc + w.active_jobs, 0),
              )}
            />
          </div>

          {fleetRes.workers.length > 0 ? (
            <div className="overflow-x-auto rounded-lg border border-zinc-800/90 bg-[#111114]">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-zinc-800 text-zinc-400">
                  <tr>
                    <th className="px-4 py-2.5 font-medium">Worker ID</th>
                    <th className="px-4 py-2.5 font-medium">Reported Status</th>
                    <th className="px-4 py-2.5 font-medium">Health</th>
                    <th className="px-4 py-2.5 font-medium">Active / Max</th>
                    <th className="px-4 py-2.5 font-medium">Last Heartbeat</th>
                    <th className="px-4 py-2.5 font-medium">Started</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-800/60">
                  {fleetRes.workers.map((w) => {
                    const ageSec =
                      (nowMs - new Date(w.last_heartbeat_at).getTime()) / 1000;
                    const isHealthy =
                      w.status === "running" &&
                      ageSec <= fleetRes.stale_after_seconds;
                    return (
                      <tr key={w.worker_id}>
                        <td className="px-4 py-2.5 font-mono text-zinc-100">
                          {w.worker_id}
                        </td>
                        <td className="px-4 py-2.5">
                          <StatusBadge status={w.status} />
                        </td>
                        <td className="px-4 py-2.5">
                          <StatusBadge
                            status={isHealthy ? "healthy" : "unavailable"}
                          />
                        </td>
                        <td className="px-4 py-2.5 font-mono text-zinc-300">
                          {w.active_jobs} / {w.max_concurrent_jobs}
                        </td>
                        <td className="px-4 py-2.5 font-mono text-zinc-400">
                          {formatDateTime(w.last_heartbeat_at)}
                        </td>
                        <td className="px-4 py-2.5 font-mono text-zinc-400">
                          {formatDateTime(w.started_at)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState
              icon={Cpu}
              title="No worker heartbeats recorded"
              description="Start a DurableWorker process to register heartbeats."
            />
          )}
        </>
      )}
    </div>
  );
}
