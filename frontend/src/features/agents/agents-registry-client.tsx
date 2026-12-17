"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { Bot, Plus, Search } from "lucide-react";
import { EmptyState } from "@/components/feedback/states";
import { useToast } from "@/components/feedback/toast-provider";
import { StatusBadge } from "@/components/ui/status-badge";
import { AEGIS_PERMISSIONS, hasPermission } from "@/lib/auth/permissions";
import { formatDateTime, truncateId } from "@/lib/utils";
import type { AgentDefinition } from "@/types/aegis";

export function AgentsRegistryClient({
  initialAgents,
  permissions,
}: {
  initialAgents: AgentDefinition[];
  permissions?: readonly string[];
}) {
  const canCreateAgent = permissions
    ? hasPermission(permissions, AEGIS_PERMISSIONS.AGENTS_WRITE)
    : true;
  const router = useRouter();
  const { pushToast } = useToast();
  const [search, setSearch] = useState("");
  const [providerFilter, setProviderFilter] = useState("all");
  const [showCreate, setShowCreate] = useState(false);

  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [provider, setProvider] = useState<"test" | "openai" | "anthropic">("test");
  const [modelName, setModelName] = useState("test-model-v1");
  const [systemPrompt, setSystemPrompt] = useState("You are a concise, reliable assistant.");
  const [temperature, setTemperature] = useState(0);
  const [maxTokens, setMaxTokens] = useState(512);
  const [timeoutSeconds, setTimeoutSeconds] = useState(30);
  const [maxTotalTokens, setMaxTotalTokens] = useState(4096);
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const filtered = initialAgents.filter((a) => {
    const matchesSearch =
      a.name.toLowerCase().includes(search.toLowerCase()) ||
      a.model_name.toLowerCase().includes(search.toLowerCase());
    const matchesProvider =
      providerFilter === "all" || a.model_provider === providerFilter;
    return matchesSearch && matchesProvider;
  });

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    setFormError(null);
    setSubmitting(true);
    try {
      const res = await fetch("/api/console/agents", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name,
          description: description || null,
          model_provider: provider,
          model_name: modelName,
          system_prompt: systemPrompt,
          configuration: {
            temperature: Number(temperature),
            max_tokens: Number(maxTokens),
            timeout_seconds: Number(timeoutSeconds),
            max_total_tokens: Number(maxTotalTokens),
          },
        }),
      });
      const data = (await res.json().catch(() => ({}))) as {
        detail?: string;
        id?: string;
      };
      if (!res.ok) {
        setFormError(data.detail ?? "Failed to create agent.");
        return;
      }
      pushToast(`Agent '${name}' registered.`);
      setShowCreate(false);
      setName("");
      setDescription("");
      router.refresh();
    } catch {
      setFormError("Network error while creating agent.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex flex-1 flex-wrap items-center gap-2">
          <div className="relative min-w-[220px] flex-1 sm:max-w-xs">
            <Search className="pointer-events-none absolute top-2.5 left-2.5 h-3.5 w-3.5 text-zinc-400" />
            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search agents or models..."
              className="w-full rounded-md border border-zinc-800 bg-[#111114] py-1.5 pr-3 pl-8 text-xs text-zinc-100 placeholder:text-zinc-400 focus:border-indigo-500 focus:outline-none"
            />
          </div>
          <select
            aria-label="Filter by provider"
            value={providerFilter}
            onChange={(e) => setProviderFilter(e.target.value)}
            className="rounded-md border border-zinc-800 bg-[#111114] px-2.5 py-1.5 text-xs text-zinc-200 focus:border-indigo-500 focus:outline-none"
          >
            <option value="all">All providers</option>
            <option value="test">test</option>
            <option value="openai">openai</option>
            <option value="anthropic">anthropic</option>
          </select>
        </div>
        {canCreateAgent ? (
          <button
            type="button"
            onClick={() => setShowCreate((v) => !v)}
            className="inline-flex items-center gap-1.5 rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
          >
            <Plus className="h-3.5 w-3.5" />
            Register Agent
          </button>
        ) : null}
      </div>

      {showCreate && canCreateAgent ? (
        <form
          onSubmit={handleCreate}
          className="space-y-4 rounded-lg border border-zinc-800 bg-[#111114] p-4"
        >
          <h2 className="text-sm font-medium text-zinc-100">Register New Agent</h2>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <div>
              <label className="block text-xs text-zinc-400">Name</label>
              <input
                required
                pattern="^[a-zA-Z0-9][a-zA-Z0-9._\-]*$"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="support-triage-agent"
                className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
              />
            </div>
            <div>
              <label className="block text-xs text-zinc-400">Provider</label>
              <select
                value={provider}
                onChange={(e) =>
                  setProvider(e.target.value as "test" | "openai" | "anthropic")
                }
                className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
              >
                <option value="test">test</option>
                <option value="openai">openai</option>
                <option value="anthropic">anthropic</option>
              </select>
            </div>
            <div>
              <label className="block text-xs text-zinc-400">Model Name</label>
              <input
                required
                value={modelName}
                onChange={(e) => setModelName(e.target.value)}
                className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
              />
            </div>
            <div>
              <label className="block text-xs text-zinc-400">Temperature</label>
              <input
                type="number"
                step="0.1"
                min="0"
                max="2"
                value={temperature}
                onChange={(e) => setTemperature(Number(e.target.value))}
                className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
              />
            </div>
            <div>
              <label className="block text-xs text-zinc-400">Max Tokens / Call</label>
              <input
                type="number"
                min="1"
                max="8192"
                value={maxTokens}
                onChange={(e) => setMaxTokens(Number(e.target.value))}
                className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
              />
            </div>
            <div>
              <label className="block text-xs text-zinc-400">Timeout (s)</label>
              <input
                type="number"
                min="1"
                max="60"
                value={timeoutSeconds}
                onChange={(e) => setTimeoutSeconds(Number(e.target.value))}
                className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
              />
            </div>
            <div>
              <label className="block text-xs text-zinc-400">Max Total Tokens</label>
              <input
                type="number"
                min="1"
                max="128000"
                value={maxTotalTokens}
                onChange={(e) => setMaxTotalTokens(Number(e.target.value))}
                className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
              />
            </div>
            <div className="sm:col-span-2">
              <label className="block text-xs text-zinc-400">Description</label>
              <input
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder="Optional operational description"
                className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
              />
            </div>
          </div>
          <div>
            <label className="block text-xs text-zinc-400">System Prompt</label>
            <textarea
              required
              rows={3}
              value={systemPrompt}
              onChange={(e) => setSystemPrompt(e.target.value)}
              className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] p-2.5 font-mono text-xs text-zinc-100"
            />
          </div>
          {formError ? <p className="text-xs text-rose-400">{formError}</p> : null}
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setShowCreate(false)}
              className="rounded border border-zinc-700 px-3 py-1.5 text-xs text-zinc-300 hover:bg-zinc-900"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              {submitting ? "Registering..." : "Create Agent"}
            </button>
          </div>
        </form>
      ) : null}

      {filtered.length > 0 ? (
        <div className="overflow-x-auto rounded-lg border border-zinc-800/90 bg-[#111114]">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800 text-zinc-400">
              <tr>
                <th className="px-4 py-2.5 font-medium">Name</th>
                <th className="px-4 py-2.5 font-medium">Provider / Model</th>
                <th className="px-4 py-2.5 font-medium">Budget</th>
                <th className="px-4 py-2.5 font-medium">Timeout</th>
                <th className="px-4 py-2.5 font-medium">Created</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/60">
              {filtered.map((agent) => (
                <tr key={agent.id} className="hover:bg-zinc-900/50">
                  <td className="px-4 py-2.5">
                    <Link
                      href={`/agents/${agent.id}`}
                      className="font-medium text-indigo-400 hover:underline"
                    >
                      {agent.name}
                    </Link>
                    <p className="font-mono text-[11px] text-zinc-400">
                      {truncateId(agent.id)}
                    </p>
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-300">
                    <StatusBadge status={agent.model_provider} className="mr-1.5" />
                    {agent.model_name}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-300">
                    {agent.configuration.max_total_tokens} tok
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-400">
                    {agent.configuration.timeout_seconds}s
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-400">
                    {formatDateTime(agent.created_at)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState
          icon={Bot}
          title="No matching agents"
          description="Register an agent definition to run prompts, configure tool policies, and run evaluations."
        />
      )}
    </div>
  );
}
