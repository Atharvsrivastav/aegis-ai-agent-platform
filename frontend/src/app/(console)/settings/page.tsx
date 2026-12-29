import type { Metadata } from "next";
import Link from "next/link";
import { PageHeader } from "@/components/layout/page-header";
import { StatusBadge } from "@/components/ui/status-badge";
import { ProviderConnectionsClient } from "@/features/settings/provider-connections-client";
import { getBackendBaseUrl } from "@/lib/api/client";
import {
  getApiHealth,
  getApiReadiness,
  getObservabilityHealth,
  getOrchestrationHealth,
} from "@/lib/api/health.api";
import {
  getProviderCatalog,
  listProviderConnections,
} from "@/lib/api/providers.api";
import { requireOperatorSession } from "@/lib/auth/session";

export const metadata: Metadata = {
  title: "Settings",
};

export default async function SettingsPage() {
  const [session, healthRes, readyRes, orchRes, obsRes, catalogRes, connRes] =
    await Promise.all([
      requireOperatorSession(),
      getApiHealth(),
      getApiReadiness(),
      getOrchestrationHealth(),
      getObservabilityHealth().catch(() => null),
      getProviderCatalog().catch(() => null),
      listProviderConnections().catch(() => null),
    ]);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Console Settings & Connectivity"
        description="Backend health probes, environment metadata, and security boundary documentation."
      />

      <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-sm font-medium text-zinc-200">
            Identity &amp; Active Organization
          </h2>
          <Link
            href="/organization"
            className="text-xs font-medium text-indigo-400 hover:text-indigo-300"
          >
            Manage Organization &amp; Members →
          </Link>
        </div>
        <dl className="mt-3 grid grid-cols-1 gap-3 text-xs sm:grid-cols-3">
          <div>
            <dt className="text-zinc-400">Signed-in User</dt>
            <dd className="mt-0.5 font-medium text-zinc-200">
              {session.user.full_name} ({session.user.email})
            </dd>
          </div>
          <div>
            <dt className="text-zinc-400">Active Organization</dt>
            <dd className="mt-0.5 font-medium text-zinc-200">
              {session.active_organization?.name ?? "None selected"}
            </dd>
          </div>
          <div>
            <dt className="text-zinc-400">Organization Role</dt>
            <dd className="mt-0.5 font-mono text-indigo-300">
              {session.active_organization?.role ?? "none"}
            </dd>
          </div>
        </dl>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
          <h2 className="text-sm font-medium text-zinc-200">Backend Connectivity</h2>
          <dl className="mt-3 space-y-2.5 text-xs">
            <div className="flex items-center justify-between">
              <dt className="text-zinc-400">Backend URL (Server-Side)</dt>
              <dd className="font-mono text-zinc-200">{getBackendBaseUrl()}</dd>
            </div>
            <div className="flex items-center justify-between">
              <dt className="text-zinc-400">Service Version</dt>
              <dd className="font-mono text-zinc-200">
                {healthRes.data?.version ?? "Unavailable"}
              </dd>
            </div>
            <div className="flex items-center justify-between">
              <dt className="text-zinc-400">Environment</dt>
              <dd className="font-mono text-zinc-200">
                {healthRes.data?.environment ?? "Unavailable"}
              </dd>
            </div>
            <div className="flex items-center justify-between">
              <dt className="text-zinc-400">API Liveness (/health)</dt>
              <dd>
                <StatusBadge status={healthRes.data?.status ?? "unavailable"} />
              </dd>
            </div>
            <div className="flex items-center justify-between">
              <dt className="text-zinc-400">Database Readiness (/ready)</dt>
              <dd>
                <StatusBadge status={readyRes.data?.checks.database ?? "unavailable"} />
              </dd>
            </div>
            <div className="flex items-center justify-between">
              <dt className="text-zinc-400">Orchestration (/health/orchestration)</dt>
              <dd>
                <StatusBadge status={orchRes.data?.status ?? "unavailable"} />
              </dd>
            </div>
            <div className="flex items-center justify-between">
              <dt className="text-zinc-400">Observability Subsystem</dt>
              <dd className="font-mono text-zinc-200">
                {obsRes
                  ? `${obsRes.traces_count} traces · ${obsRes.spans_count} spans · ${obsRes.active_pricing_rules} pricing rules`
                  : "Unavailable"}
              </dd>
            </div>
          </dl>
        </div>

        <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
          <h2 className="text-sm font-medium text-zinc-200">
            Security & Authentication Boundary
          </h2>
          <ul className="mt-3 space-y-2 text-xs text-zinc-400">
            <li>
              • Backend <code className="text-zinc-200">X-API-Key</code> is injected
              strictly on the Next.js server and never bundled into browser JavaScript.
            </li>
            <li>
              • Console access uses an <code className="text-zinc-200">HttpOnly</code>,{" "}
              <code className="text-zinc-200">SameSite=Lax</code> HMAC-signed session
              cookie (<code className="text-zinc-200">aegis_console_session</code>).
            </li>
            <li>
              • Multi-user organization membership and per-user RBAC (
              <code className="text-zinc-200">owner</code>,{" "}
              <code className="text-zinc-200">admin</code>,{" "}
              <code className="text-zinc-200">developer</code>,{" "}
              <code className="text-zinc-200">viewer</code>) are enforced on every
              request alongside PostgreSQL{" "}
              <code className="text-zinc-200">FORCE RLS</code>.
            </li>
            <li>
              • Tool permissions are enforced exclusively by backend{" "}
              <code className="text-zinc-200">ToolGuard</code> (default-deny).
            </li>
          </ul>
        </div>
      </div>

      <ProviderConnectionsClient
        catalog={catalogRes?.providers ?? []}
        initialConnections={connRes?.items ?? []}
        permissions={session.permissions}
      />
    </div>
  );
}
