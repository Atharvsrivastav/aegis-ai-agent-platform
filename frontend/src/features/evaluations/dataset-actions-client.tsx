"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { Play, Plus } from "lucide-react";
import { useToast } from "@/components/feedback/toast-provider";
import type { AgentDefinition } from "@/types/aegis";

export function DatasetActionsClient({
  datasetId,
  isImmutable,
  agents,
}: {
  datasetId: string;
  isImmutable: boolean;
  agents: AgentDefinition[];
}) {
  const router = useRouter();
  const { pushToast } = useToast();

  // Add case state
  const [caseKey, setCaseKey] = useState("");
  const [inputPrompt, setInputPrompt] = useState("");
  const [requiredSubstrings, setRequiredSubstrings] = useState("");
  const [addingCase, setAddingCase] = useState(false);

  // Run evaluation job state
  const [selectedAgentId, setSelectedAgentId] = useState(agents[0]?.id ?? "");
  const [tokenBudget, setTokenBudget] = useState("2000");
  const [deadlineSeconds, setDeadlineSeconds] = useState("120");
  const [submittingJob, setSubmittingJob] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleAddCase(e: React.FormEvent) {
    e.preventDefault();
    setAddingCase(true);
    setError(null);
    try {
      const substrings = requiredSubstrings
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const res = await fetch(`/api/console/evaluations/datasets/${datasetId}/cases`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          case_key: caseKey,
          input_prompt: inputPrompt,
          input_context: {},
          assertions: { required_substrings: substrings },
        }),
      });
      const data = (await res.json().catch(() => ({}))) as { detail?: string };
      if (!res.ok) {
        setError(data.detail ?? "Failed to add case.");
        return;
      }
      pushToast(`Case '${caseKey}' added.`);
      setCaseKey("");
      setInputPrompt("");
      setRequiredSubstrings("");
      router.refresh();
    } finally {
      setAddingCase(false);
    }
  }

  async function handleEnqueueEvaluation(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedAgentId) return;
    setSubmittingJob(true);
    setError(null);
    try {
      const res = await fetch("/api/console/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          job_type: "evaluation_execution",
          payload: {
            dataset_id: datasetId,
            agent_id: selectedAgentId,
            evaluator_config: {
              suite_token_budget: tokenBudget ? Number(tokenBudget) : null,
              suite_deadline_seconds: Number(deadlineSeconds) || 120,
            },
          },
        }),
      });
      const data = (await res.json().catch(() => ({}))) as {
        job_id?: string;
        detail?: string;
      };
      if (!res.ok) {
        setError(data.detail ?? "Failed to enqueue evaluation job.");
        return;
      }
      pushToast(`Evaluation job ${data.job_id?.slice(0, 8)} queued.`);
      router.push(`/jobs/${data.job_id}`);
    } finally {
      setSubmittingJob(false);
    }
  }

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
      <form
        onSubmit={handleEnqueueEvaluation}
        className="space-y-3 rounded-lg border border-zinc-800/90 bg-[#111114] p-4"
      >
        <h2 className="text-sm font-medium text-zinc-100">
          Queue Durable Evaluation Run
        </h2>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div className="sm:col-span-3">
            <label className="block text-xs text-zinc-400">Target Agent</label>
            <select
              required
              value={selectedAgentId}
              onChange={(e) => setSelectedAgentId(e.target.value)}
              className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
            >
              {agents.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name} ({a.model_provider}/{a.model_name})
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-xs text-zinc-400">Token Budget</label>
            <input
              type="number"
              min="1"
              max="500000"
              value={tokenBudget}
              onChange={(e) => setTokenBudget(e.target.value)}
              className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
            />
          </div>
          <div>
            <label className="block text-xs text-zinc-400">Deadline (s)</label>
            <input
              type="number"
              min="1"
              max="300"
              value={deadlineSeconds}
              onChange={(e) => setDeadlineSeconds(e.target.value)}
              className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
            />
          </div>
        </div>
        {error ? <p className="text-xs text-rose-400">{error}</p> : null}
        <button
          type="submit"
          disabled={submittingJob || agents.length === 0}
          className="inline-flex items-center gap-1.5 rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
        >
          <Play className="h-3.5 w-3.5" />
          {submittingJob ? "Queueing..." : "Queue Evaluation Job"}
        </button>
      </form>

      <form
        onSubmit={handleAddCase}
        className="space-y-3 rounded-lg border border-zinc-800/90 bg-[#111114] p-4"
      >
        <h2 className="text-sm font-medium text-zinc-100">Add Evaluation Case</h2>
        {isImmutable ? (
          <p className="text-xs text-amber-300">
            This dataset version is immutable because an evaluation run references it.
          </p>
        ) : (
          <>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <input
                required
                value={caseKey}
                onChange={(e) => setCaseKey(e.target.value)}
                placeholder="case-key-1"
                className="rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
              />
              <input
                value={requiredSubstrings}
                onChange={(e) => setRequiredSubstrings(e.target.value)}
                placeholder="Required substrings (comma-separated)"
                className="rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
              />
            </div>
            <textarea
              required
              rows={2}
              value={inputPrompt}
              onChange={(e) => setInputPrompt(e.target.value)}
              placeholder="Target agent input prompt..."
              className="w-full rounded border border-zinc-800 bg-[#09090b] p-2 text-xs text-zinc-100"
            />
            <button
              type="submit"
              disabled={addingCase}
              className="inline-flex items-center gap-1.5 rounded border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800 disabled:opacity-50"
            >
              <Plus className="h-3.5 w-3.5" />
              {addingCase ? "Adding..." : "Add Case"}
            </button>
          </>
        )}
      </form>
    </div>
  );
}
