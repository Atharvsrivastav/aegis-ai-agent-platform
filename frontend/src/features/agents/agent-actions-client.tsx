"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { Play, Save, Workflow } from "lucide-react";
import { useToast } from "@/components/feedback/toast-provider";
import { StatusBadge } from "@/components/ui/status-badge";
import { AEGIS_PERMISSIONS, hasPermission } from "@/lib/auth/permissions";
import type { AgentDefinition, AgentRun } from "@/types/aegis";

export function AgentActionsClient({
  agent,
  permissions,
}: {
  agent: AgentDefinition;
  permissions?: readonly string[];
}) {
  const canExecute = permissions
    ? hasPermission(permissions, AEGIS_PERMISSIONS.AGENTS_EXECUTE)
    : true;
  const canQueueJob = permissions
    ? hasPermission(permissions, AEGIS_PERMISSIONS.JOBS_MANAGE)
    : true;
  const canEdit = permissions
    ? hasPermission(permissions, AEGIS_PERMISSIONS.AGENTS_WRITE)
    : true;
  const router = useRouter();
  const { pushToast } = useToast();

  // Edit state
  const [description, setDescription] = useState(agent.description ?? "");
  const [systemPrompt, setSystemPrompt] = useState(agent.system_prompt);
  const [temperature, setTemperature] = useState(agent.configuration.temperature);
  const [maxTokens, setMaxTokens] = useState(agent.configuration.max_tokens);
  const [timeoutSeconds, setTimeoutSeconds] = useState(agent.configuration.timeout_seconds);
  const [maxTotalTokens, setMaxTotalTokens] = useState(agent.configuration.max_total_tokens);
  const [saving, setSaving] = useState(false);

  // Run state
  const [prompt, setPrompt] = useState("");
  const [contextJson, setContextJson] = useState("{}");
  const [runningSync, setRunningSync] = useState(false);
  const [queueingJob, setQueueingJob] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [lastRun, setLastRun] = useState<AgentRun | null>(null);

  async function handleSave(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setActionError(null);
    try {
      const res = await fetch(`/api/console/agents/${agent.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          description: description || null,
          system_prompt: systemPrompt,
          configuration: {
            ...agent.configuration,
            temperature: Number(temperature),
            max_tokens: Number(maxTokens),
            timeout_seconds: Number(timeoutSeconds),
            max_total_tokens: Number(maxTotalTokens),
          },
        }),
      });
      const data = (await res.json().catch(() => ({}))) as { detail?: string };
      if (!res.ok) {
        setActionError(data.detail ?? "Failed to update agent.");
        return;
      }
      pushToast("Agent configuration updated.");
      router.refresh();
    } finally {
      setSaving(false);
    }
  }

  async function handleRunSync(e: React.FormEvent) {
    e.preventDefault();
    if (!prompt.trim()) return;
    let parsedContext: Record<string, unknown> = {};
    try {
      const raw = JSON.parse(contextJson || "{}");
      if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
        setActionError("Context must be a JSON object.");
        return;
      }
      parsedContext = raw as Record<string, unknown>;
    } catch {
      setActionError("Context must be valid JSON.");
      return;
    }
    setRunningSync(true);
    setActionError(null);
    try {
      const res = await fetch("/api/console/runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          agent_id: agent.id,
          input: { prompt, context: parsedContext },
        }),
      });
      const data = (await res.json().catch(() => ({}))) as AgentRun & {
        detail?: string;
      };
      if (!res.ok) {
        setActionError(data.detail ?? "Execution failed.");
        return;
      }
      setLastRun(data);
      pushToast(`Run completed (${data.status ?? "done"}).`);
      router.refresh();
    } finally {
      setRunningSync(false);
    }
  }

  async function handleQueueJob() {
    if (!prompt.trim()) return;
    setQueueingJob(true);
    setActionError(null);
    try {
      const res = await fetch("/api/console/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          job_type: "agent_execution",
          payload: { agent_id: agent.id, prompt, context: {} },
        }),
      });
      const data = (await res.json().catch(() => ({}))) as {
        job_id?: string;
        detail?: string;
      };
      if (!res.ok) {
        setActionError(data.detail ?? "Failed to queue durable job.");
        return;
      }
      pushToast(`Durable job ${data.job_id?.slice(0, 8)} queued.`);
      setPrompt("");
      router.refresh();
    } finally {
      setQueueingJob(false);
    }
  }

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
      <form
        onSubmit={handleRunSync}
        className="space-y-3 rounded-lg border border-zinc-800/90 bg-[#111114] p-4"
      >
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-sm font-medium text-zinc-100">Execute Agent</h2>
          {agent.validation_status ? (
            <StatusBadge
              status={
                agent.validation_status === "validated"
                  ? "operational"
                  : agent.validation_status
              }
            />
          ) : null}
        </div>
        <p className="text-xs text-zinc-400">
          Run synchronously or enqueue a durable background job for worker execution.
        </p>
        <textarea
          rows={4}
          required
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
          placeholder="Enter prompt to execute..."
          className="w-full rounded border border-zinc-800 bg-[#09090b] p-2.5 text-xs text-zinc-100 placeholder:text-zinc-600 focus:border-indigo-500 focus:outline-none"
        />
        <div>
          <label className="block text-[11px] text-zinc-400">
            Execution Context (JSON)
          </label>
          <textarea
            rows={2}
            value={contextJson}
            onChange={(e) => setContextJson(e.target.value)}
            className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] p-2 font-mono text-[11px] text-zinc-200 focus:border-indigo-500 focus:outline-none"
          />
        </div>
        {actionError ? <p className="text-xs text-rose-400">{actionError}</p> : null}
        {lastRun ? (
          <div className="space-y-2 rounded border border-zinc-800 bg-[#09090b] p-3 text-xs">
            <div className="flex items-center justify-between">
              <StatusBadge status={lastRun.status} />
              <Link
                href={`/executions/${lastRun.id}`}
                className="text-[11px] text-indigo-400 hover:underline"
              >
                Inspect Execution &amp; Trace →
              </Link>
            </div>
            {lastRun.output ? (
              <div className="space-y-1 text-zinc-300">
                <p className="font-medium text-zinc-100">{lastRun.output.summary}</p>
                <p className="whitespace-pre-wrap text-zinc-300">
                  {lastRun.output.answer}
                </p>
              </div>
            ) : null}
            {lastRun.error ? (
              <p className="text-rose-300">
                [{lastRun.error.category}] {lastRun.error.message}
              </p>
            ) : null}
            {lastRun.token_usage ? (
              <p className="font-mono text-[11px] text-zinc-500">
                Tokens: {lastRun.token_usage.total_tokens} · Est. Cost:{" "}
                {lastRun.estimated_cost ?? "N/A"}
              </p>
            ) : null}
          </div>
        ) : null}
        <div className="flex flex-wrap gap-2">
          {canExecute ? (
            <button
              type="submit"
              disabled={runningSync || queueingJob}
              className="inline-flex items-center gap-1.5 rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5" />
              {runningSync ? "Executing..." : "Run Synchronously"}
            </button>
          ) : null}
          {canQueueJob ? (
            <button
              type="button"
              onClick={handleQueueJob}
              disabled={runningSync || queueingJob || !prompt.trim()}
              className="inline-flex items-center gap-1.5 rounded border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800 disabled:opacity-50"
            >
              <Workflow className="h-3.5 w-3.5" />
              {queueingJob ? "Queueing..." : "Queue Durable Job"}
            </button>
          ) : null}
          {!canExecute && !canQueueJob ? (
            <p className="text-xs text-zinc-400">
              Read-only role: <span className="font-mono">agents:execute</span> or{" "}
              <span className="font-mono">jobs:manage</span> required.
            </p>
          ) : null}
        </div>
      </form>

      <form
        onSubmit={handleSave}
        className="space-y-3 rounded-lg border border-zinc-800/90 bg-[#111114] p-4"
      >
        <h2 className="text-sm font-medium text-zinc-100">Edit Configuration</h2>
        <div>
          <label className="block text-xs text-zinc-400">Description</label>
          <input
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
          />
        </div>
        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
          <div>
            <label className="block text-[11px] text-zinc-400">Temp</label>
            <input
              type="number"
              step="0.1"
              min="0"
              max="2"
              value={temperature}
              onChange={(e) => setTemperature(Number(e.target.value))}
              className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2 py-1 text-xs text-zinc-100"
            />
          </div>
          <div>
            <label className="block text-[11px] text-zinc-400">Max Tokens</label>
            <input
              type="number"
              min="1"
              max="8192"
              value={maxTokens}
              onChange={(e) => setMaxTokens(Number(e.target.value))}
              className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2 py-1 text-xs text-zinc-100"
            />
          </div>
          <div>
            <label className="block text-[11px] text-zinc-400">Timeout (s)</label>
            <input
              type="number"
              min="1"
              max="60"
              value={timeoutSeconds}
              onChange={(e) => setTimeoutSeconds(Number(e.target.value))}
              className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2 py-1 text-xs text-zinc-100"
            />
          </div>
          <div>
            <label className="block text-[11px] text-zinc-400">Total Cap</label>
            <input
              type="number"
              min="1"
              max="128000"
              value={maxTotalTokens}
              onChange={(e) => setMaxTotalTokens(Number(e.target.value))}
              className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2 py-1 text-xs text-zinc-100"
            />
          </div>
        </div>
        <div>
          <label className="block text-xs text-zinc-400">System Prompt</label>
          <textarea
            rows={3}
            required
            value={systemPrompt}
            onChange={(e) => setSystemPrompt(e.target.value)}
            className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] p-2 font-mono text-xs text-zinc-100"
          />
        </div>
        {canEdit ? (
          <button
            type="submit"
            disabled={saving}
            className="inline-flex items-center gap-1.5 rounded border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium text-zinc-100 hover:bg-zinc-800 disabled:opacity-50"
          >
            <Save className="h-3.5 w-3.5" />
            {saving ? "Saving..." : "Save Changes"}
          </button>
        ) : (
          <p className="text-xs text-zinc-400">
            Read-only role: <span className="font-mono">agents:write</span> required to edit.
          </p>
        )}
      </form>
    </div>
  );
}
