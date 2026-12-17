"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { Plus } from "lucide-react";
import { useToast } from "@/components/feedback/toast-provider";
import { AEGIS_PERMISSIONS, hasPermission } from "@/lib/auth/permissions";

export function CreateDatasetForm({
  permissions,
}: {
  permissions?: readonly string[];
}) {
  const canWrite = permissions
    ? hasPermission(permissions, AEGIS_PERMISSIONS.EVALUATIONS_WRITE)
    : true;
  const router = useRouter();
  const { pushToast } = useToast();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const res = await fetch("/api/console/evaluations/datasets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, description: description || null }),
      });
      const data = (await res.json().catch(() => ({}))) as { detail?: string };
      if (!res.ok) {
        setError(data.detail ?? "Failed to create dataset.");
        return;
      }
      pushToast(`Dataset '${name}' created.`);
      setOpen(false);
      setName("");
      setDescription("");
      router.refresh();
    } finally {
      setSubmitting(false);
    }
  }

  if (!canWrite) {
    return null;
  }

  if (!open) {
    return (
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="inline-flex items-center gap-1.5 rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
      >
        <Plus className="h-3.5 w-3.5" />
        New Dataset
      </button>
    );
  }

  return (
    <form
      onSubmit={onSubmit}
      className="mb-4 space-y-3 rounded-lg border border-zinc-800 bg-[#111114] p-4"
    >
      <h2 className="text-sm font-medium text-zinc-100">Create Evaluation Dataset</h2>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <input
          required
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="support-regression-v1"
          className="rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
        />
        <input
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          placeholder="Optional description"
          className="rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
        />
      </div>
      {error ? <p className="text-xs text-rose-400">{error}</p> : null}
      <div className="flex justify-end gap-2">
        <button
          type="button"
          onClick={() => setOpen(false)}
          className="rounded border border-zinc-700 px-3 py-1.5 text-xs text-zinc-300"
        >
          Cancel
        </button>
        <button
          type="submit"
          disabled={submitting}
          className="rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50"
        >
          {submitting ? "Creating..." : "Create"}
        </button>
      </div>
    </form>
  );
}
