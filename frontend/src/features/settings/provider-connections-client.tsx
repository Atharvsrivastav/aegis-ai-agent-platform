"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { KeyRound, Plug, RefreshCw, ShieldOff, Trash2, CheckCircle2, AlertTriangle } from "lucide-react";
import { useToast } from "@/components/feedback/toast-provider";
import { StatusBadge } from "@/components/ui/status-badge";
import { AEGIS_PERMISSIONS, hasPermission } from "@/lib/auth/permissions";
import { formatDateTime } from "@/lib/utils";
import type {
  ModelProvider,
  ProviderCatalogEntry,
  ProviderConnection,
} from "@/types/aegis";

export function ProviderConnectionsClient({
  catalog,
  initialConnections,
  permissions,
}: {
  catalog: ProviderCatalogEntry[];
  initialConnections: ProviderConnection[];
  permissions?: readonly string[];
}) {
  const canManage = permissions
    ? hasPermission(permissions, AEGIS_PERMISSIONS.ORG_ADMIN)
    : false;
  const router = useRouter();
  const { pushToast } = useToast();

  const [connections, setConnections] = useState<ProviderConnection[]>(initialConnections);
  const [showCreate, setShowCreate] = useState(false);

  const defaultProvider = (catalog[0]?.id ?? "openai") as ModelProvider;
  const [name, setName] = useState("");
  const [provider, setProvider] = useState<ModelProvider>(defaultProvider);
  const [authMode, setAuthMode] = useState<"env_managed" | "byok">("byok");
  const [credentials, setCredentials] = useState<Record<string, string>>({});
  const [config, setConfig] = useState<Record<string, string>>({});
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [testingId, setTestingId] = useState<string | null>(null);
  const [rotatingId, setRotatingId] = useState<string | null>(null);
  const [rotateSecret, setRotateSecret] = useState("");
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const activeSpec = catalog.find((c) => c.id === provider);

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    setErrorMsg(null);
    setSubmitting(true);
    try {
      const res = await fetch("/api/console/providers/connections", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name,
          provider,
          auth_mode: authMode,
          credentials: authMode === "byok" ? credentials : {},
          config,
        }),
      });
      const data = (await res.json().catch(() => ({}))) as ProviderConnection & {
        detail?: string;
      };
      if (!res.ok) {
        setErrorMsg(data.detail ?? "Failed to create provider connection.");
        return;
      }
      setConnections((prev) => [data, ...prev]);
      pushToast(`Provider connection '${name}' created.`);
      setShowCreate(false);
      setName("");
      setCredentials({});
      setConfig({});
      router.refresh();
    } catch {
      setErrorMsg("Network error while creating provider connection.");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleTest(connId: string) {
    setTestingId(connId);
    setErrorMsg(null);
    try {
      const res = await fetch(
        `/api/console/providers/connections/${encodeURIComponent(connId)}/test`,
        { method: "POST" },
      );
      const data = (await res.json().catch(() => ({}))) as {
        ok?: boolean;
        status?: string;
        message?: string;
        discovered_models?: Array<{ id: string; display_name?: string | null }>;
        tested_at?: string;
        detail?: string;
      };
      if (!res.ok) {
        setErrorMsg(data.detail ?? "Connection test failed.");
        return;
      }
      setConnections((prev) =>
        prev.map((c) =>
          c.id === connId
            ? {
                ...c,
                status: data.status ?? (data.ok ? "healthy" : "error"),
                last_tested_at: data.tested_at ?? new Date().toISOString(),
                last_error: data.ok ? null : (data.message ?? "Connection failed."),
                discovered_models:
                  data.discovered_models && data.discovered_models.length > 0
                    ? data.discovered_models
                    : c.discovered_models,
              }
            : c,
        ),
      );
      pushToast(data.message ?? (data.ok ? "Connection verified." : "Connection failed."));
      router.refresh();
    } finally {
      setTestingId(null);
    }
  }

  async function handleRotate(conn: ProviderConnection) {
    if (!rotateSecret.trim()) return;
    setErrorMsg(null);
    try {
      const res = await fetch(
        `/api/console/providers/connections/${encodeURIComponent(conn.id)}`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ credentials: { api_key: rotateSecret.trim() } }),
        },
      );
      const data = (await res.json().catch(() => ({}))) as ProviderConnection & {
        detail?: string;
      };
      if (!res.ok) {
        setErrorMsg(data.detail ?? "Failed to rotate credentials.");
        return;
      }
      setConnections((prev) => prev.map((c) => (c.id === conn.id ? data : c)));
      setRotatingId(null);
      setRotateSecret("");
      pushToast("Credentials rotated. Run Test Connection to re-verify.");
      router.refresh();
    } catch {
      setErrorMsg("Network error while rotating credentials.");
    }
  }

  async function handleRevoke(conn: ProviderConnection) {
    setErrorMsg(null);
    const res = await fetch(
      `/api/console/providers/connections/${encodeURIComponent(conn.id)}/revoke`,
      { method: "POST" },
    );
    const data = (await res.json().catch(() => ({}))) as ProviderConnection & {
      detail?: string;
    };
    if (!res.ok) {
      setErrorMsg(data.detail ?? "Failed to revoke connection.");
      return;
    }
    setConnections((prev) => prev.map((c) => (c.id === conn.id ? data : c)));
    pushToast(`Connection '${conn.name}' revoked.`);
    router.refresh();
  }

  async function handleDelete(conn: ProviderConnection) {
    setErrorMsg(null);
    setDeletingId(conn.id);
    try {
      const res = await fetch(
        `/api/console/providers/connections/${encodeURIComponent(conn.id)}`,
        { method: "DELETE" },
      );
      if (!res.ok) {
        const data = (await res.json().catch(() => ({}))) as { detail?: string };
        setErrorMsg(data.detail ?? "Failed to delete connection.");
        return;
      }
      setConnections((prev) => prev.filter((c) => c.id !== conn.id));
      setConfirmDeleteId(null);
      pushToast(`Connection '${conn.name}' deleted.`);
      router.refresh();
    } catch {
      setErrorMsg("Network error while deleting connection.");
    } finally {
      setDeletingId(null);
    }
  }

  return (
    <div className="space-y-4 rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-medium text-zinc-100">
            AI Provider Connections
          </h2>
          <p className="mt-0.5 text-xs text-zinc-400">
            Configure central environment-managed or AES-256-GCM encrypted organization BYOK
            credentials, test connectivity, and discover available models.
          </p>
        </div>
        {canManage ? (
          <button
            type="button"
            onClick={() => setShowCreate((v) => !v)}
            className="inline-flex items-center gap-1.5 rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
          >
            <Plug className="h-3.5 w-3.5" />
            Add Provider Connection
          </button>
        ) : null}
      </div>

      {/* Central Provider Availability Summary */}
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
        {catalog.map((spec) => (
          <div
            key={spec.id}
            className="flex items-center justify-between rounded border border-zinc-800 bg-[#09090b] px-3 py-2 text-xs"
          >
            <div>
              <div className="font-medium text-zinc-200">{spec.display_name}</div>
              <div className="text-[11px] text-zinc-400">
                {spec.models.length} catalog model{spec.models.length === 1 ? "" : "s"}
              </div>
            </div>
            {spec.env_configured ? (
              <span className="inline-flex items-center gap-1 text-[11px] text-emerald-400">
                <CheckCircle2 className="h-3 w-3" /> Env Ready
              </span>
            ) : (
              <span className="inline-flex items-center gap-1 text-[11px] text-zinc-400">
                <AlertTriangle className="h-3 w-3" /> BYOK / Unset
              </span>
            )}
          </div>
        ))}
      </div>

      {errorMsg ? (
        <div className="rounded border border-rose-500/40 bg-rose-950/30 px-3 py-2 text-xs text-rose-300">
          {errorMsg}
        </div>
      ) : null}

      {showCreate && canManage ? (
        <form
          onSubmit={handleCreate}
          className="space-y-3 rounded-md border border-zinc-800 bg-[#09090b] p-4"
        >
          <h3 className="text-xs font-medium text-zinc-200">New Provider Connection</h3>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div>
              <label className="block text-xs text-zinc-400">Connection Name</label>
              <input
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="e.g. openai-staging"
                className="mt-1 w-full rounded border border-zinc-800 bg-[#111114] px-2.5 py-1.5 text-xs text-zinc-100"
              />
            </div>
            <div>
              <label className="block text-xs text-zinc-400">Provider</label>
              <select
                value={provider}
                onChange={(e) => {
                  const next = e.target.value as ModelProvider;
                  setProvider(next);
                  setCredentials({});
                  setConfig({});
                }}
                className="mt-1 w-full rounded border border-zinc-800 bg-[#111114] px-2.5 py-1.5 text-xs text-zinc-100"
              >
                {catalog.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.display_name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-xs text-zinc-400">Credential Mode</label>
              <select
                value={authMode}
                onChange={(e) =>
                  setAuthMode(e.target.value as "env_managed" | "byok")
                }
                className="mt-1 w-full rounded border border-zinc-800 bg-[#111114] px-2.5 py-1.5 text-xs text-zinc-100"
              >
                <option value="byok">Organization BYOK (Encrypted)</option>
                <option value="env_managed">Central Env-Managed</option>
              </select>
            </div>
          </div>

          {activeSpec && activeSpec.config_fields.length > 0 ? (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              {activeSpec.config_fields.map((field) => (
                <div key={field}>
                  <label className="block text-xs text-zinc-400">{field}</label>
                  <input
                    value={config[field] ?? ""}
                    onChange={(e) =>
                      setConfig((prev) => ({ ...prev, [field]: e.target.value }))
                    }
                    placeholder={
                      field === "base_url"
                        ? "https://..."
                        : field === "region"
                          ? "us-east-1"
                          : field
                    }
                    className="mt-1 w-full rounded border border-zinc-800 bg-[#111114] px-2.5 py-1.5 text-xs text-zinc-100"
                  />
                </div>
              ))}
            </div>
          ) : null}

          {authMode === "byok" && activeSpec && activeSpec.credential_fields.length > 0 ? (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              {activeSpec.credential_fields.map((field) => (
                <div key={field}>
                  <label className="block text-xs text-zinc-400">{field}</label>
                  <input
                    type="password"
                    required
                    autoComplete="off"
                    value={credentials[field] ?? ""}
                    onChange={(e) =>
                      setCredentials((prev) => ({ ...prev, [field]: e.target.value }))
                    }
                    placeholder="Stored encrypted with AES-256-GCM; never returned"
                    className="mt-1 w-full rounded border border-zinc-800 bg-[#111114] px-2.5 py-1.5 text-xs text-zinc-100"
                  />
                </div>
              ))}
            </div>
          ) : null}

          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setShowCreate(false)}
              className="rounded border border-zinc-700 px-3 py-1.5 text-xs text-zinc-300 hover:bg-zinc-800"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              {submitting ? "Saving..." : "Save Connection"}
            </button>
          </div>
        </form>
      ) : null}

      {/* Connections List */}
      {connections.length === 0 ? (
        <p className="text-xs text-zinc-400">
          No organization provider connections configured yet.
        </p>
      ) : (
        <div className="space-y-2">
          {connections.map((conn) => (
            <div
              key={conn.id}
              className="rounded border border-zinc-800 bg-[#09090b] p-3 text-xs"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="font-medium text-zinc-100">{conn.name}</span>
                  <StatusBadge status={conn.provider} />
                  <StatusBadge status={conn.status} />
                  <span className="font-mono text-[11px] text-zinc-400">
                    {conn.auth_mode}
                    {conn.credential_hint ? ` (${conn.credential_hint})` : ""}
                  </span>
                </div>
                {canManage ? (
                  <div className="flex flex-wrap items-center gap-2">
                    {conn.status !== "revoked" ? (
                      <>
                        <button
                          type="button"
                          disabled={testingId === conn.id}
                          onClick={() => handleTest(conn.id)}
                          className="inline-flex items-center gap-1 rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1 text-[11px] text-zinc-200 hover:bg-zinc-800 disabled:opacity-50"
                        >
                          <RefreshCw className="h-3 w-3" />
                          {testingId === conn.id ? "Testing..." : "Test & Discover"}
                        </button>
                        {conn.auth_mode === "byok" ? (
                          <button
                            type="button"
                            onClick={() =>
                              setRotatingId((cur) => (cur === conn.id ? null : conn.id))
                            }
                            className="inline-flex items-center gap-1 rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1 text-[11px] text-zinc-200 hover:bg-zinc-800"
                          >
                            <KeyRound className="h-3 w-3" />
                            Rotate Key
                          </button>
                        ) : null}
                        <button
                          type="button"
                          onClick={() => handleRevoke(conn)}
                          className="inline-flex items-center gap-1 rounded border border-amber-800/70 bg-amber-950/30 px-2.5 py-1 text-[11px] text-amber-300 hover:bg-amber-950/60"
                        >
                          <ShieldOff className="h-3 w-3" />
                          Revoke
                        </button>
                      </>
                    ) : null}
                    {confirmDeleteId === conn.id ? (
                      <>
                        <button
                          type="button"
                          disabled={deletingId === conn.id}
                          onClick={() => handleDelete(conn)}
                          className="inline-flex items-center gap-1 rounded border border-rose-600 bg-rose-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-rose-500 disabled:opacity-50"
                        >
                          <Trash2 className="h-3 w-3" />
                          {deletingId === conn.id ? "Deleting..." : "Confirm Delete"}
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteId(null)}
                          className="rounded border border-zinc-700 px-2 py-1 text-[11px] text-zinc-300 hover:bg-zinc-800"
                        >
                          Cancel
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setConfirmDeleteId(conn.id)}
                        className="inline-flex items-center gap-1 rounded border border-rose-800/70 bg-rose-950/30 px-2.5 py-1 text-[11px] text-rose-300 hover:bg-rose-950/60"
                      >
                        <Trash2 className="h-3 w-3" />
                        Delete
                      </button>
                    )}
                  </div>
                ) : null}
              </div>

              {conn.last_error ? (
                <div className="mt-2 rounded bg-rose-950/30 px-2.5 py-1.5 text-[11px] text-rose-300">
                  {conn.last_error}
                </div>
              ) : null}

              <div className="mt-2 flex flex-wrap gap-4 text-[11px] text-zinc-400">
                <span>
                  Models discovered: {conn.discovered_models?.length ?? 0}
                </span>
                <span>
                  Last tested:{" "}
                  {conn.last_tested_at ? formatDateTime(conn.last_tested_at) : "Never"}
                </span>
              </div>

              {rotatingId === conn.id ? (
                <div className="mt-2 flex items-center gap-2">
                  <input
                    type="password"
                    autoComplete="off"
                    value={rotateSecret}
                    onChange={(e) => setRotateSecret(e.target.value)}
                    placeholder="Enter new API key..."
                    className="flex-1 rounded border border-zinc-800 bg-[#111114] px-2.5 py-1 text-xs text-zinc-100"
                  />
                  <button
                    type="button"
                    onClick={() => handleRotate(conn)}
                    className="rounded bg-indigo-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-indigo-500"
                  >
                    Save New Key
                  </button>
                </div>
              ) : null}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
