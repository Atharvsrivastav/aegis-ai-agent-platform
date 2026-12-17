"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { Trash2, ShieldCheck } from "lucide-react";
import { ConfirmDialog } from "@/components/feedback/confirm-dialog";
import { useToast } from "@/components/feedback/toast-provider";
import { StatusBadge } from "@/components/ui/status-badge";
import { AEGIS_PERMISSIONS, hasPermission } from "@/lib/auth/permissions";
import type { ToolPolicy, ToolSpec } from "@/types/aegis";

export function ToolPolicyManagerClient({
  agentId,
  tools,
  policies,
  permissions,
}: {
  agentId: string;
  tools: ToolSpec[];
  policies: ToolPolicy[];
  permissions?: readonly string[];
}) {
  const canManageTools = permissions
    ? hasPermission(permissions, AEGIS_PERMISSIONS.TOOLS_MANAGE)
    : true;
  const router = useRouter();
  const { pushToast } = useToast();
  const [selectedTool, setSelectedTool] = useState(tools[0]?.name ?? "echo");
  const [effect, setEffect] = useState<"allow" | "deny">("allow");
  const [maxCalls, setMaxCalls] = useState(5);
  const [blockedSubstrings, setBlockedSubstrings] = useState("");
  const [saving, setSaving] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null);
  const [confirmAllowOpen, setConfirmAllowOpen] = useState(false);

  async function submitPolicy() {
    setSaving(true);
    try {
      const res = await fetch("/api/console/tools/policies", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          agent_id: agentId,
          tool_name: selectedTool,
          effect,
          is_active: true,
          max_calls_per_run: Number(maxCalls),
          argument_constraints: {
            blocked_substrings: blockedSubstrings
              .split(",")
              .map((s) => s.trim())
              .filter(Boolean),
            max_arg_bytes: 4096,
          },
        }),
      });
      if (!res.ok) {
        const data = (await res.json().catch(() => ({}))) as { detail?: string };
        pushToast(data.detail ?? "Policy update failed.", "error");
        return;
      }
      pushToast(`Policy '${effect}' saved for ${selectedTool}.`);
      setConfirmAllowOpen(false);
      router.refresh();
    } finally {
      setSaving(false);
    }
  }

  async function confirmDelete() {
    if (!deleteTarget) return;
    setSaving(true);
    try {
      const res = await fetch("/api/console/tools/policies", {
        method: "DELETE",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ agent_id: agentId, tool_name: deleteTarget }),
      });
      if (!res.ok) {
        pushToast("Failed to delete tool policy.", "error");
        return;
      }
      pushToast(`Removed policy for ${deleteTarget} (reverted to default-deny).`);
      setDeleteTarget(null);
      router.refresh();
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-6">
      {canManageTools ? (
        <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
        <h2 className="text-sm font-medium text-zinc-100">Upsert Tool Policy</h2>
        <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-4">
          <div>
            <label className="block text-xs text-zinc-400">Tool</label>
            <select
              value={selectedTool}
              onChange={(e) => setSelectedTool(e.target.value)}
              className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
            >
              {tools.map((t) => (
                <option key={t.name} value={t.name}>
                  {t.name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-xs text-zinc-400">Effect</label>
            <select
              value={effect}
              onChange={(e) => setEffect(e.target.value as "allow" | "deny")}
              className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
            >
              <option value="allow">allow</option>
              <option value="deny">deny</option>
            </select>
          </div>
          <div>
            <label className="block text-xs text-zinc-400">Max Calls / Run</label>
            <input
              type="number"
              min="1"
              max="50"
              value={maxCalls}
              onChange={(e) => setMaxCalls(Number(e.target.value))}
              className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
            />
          </div>
          <div>
            <label className="block text-xs text-zinc-400">Blocked Substrings</label>
            <input
              value={blockedSubstrings}
              onChange={(e) => setBlockedSubstrings(e.target.value)}
              placeholder="secret, token"
              className="mt-1 w-full rounded border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100"
            />
          </div>
        </div>
        <button
          type="button"
          onClick={() =>
            effect === "allow" ? setConfirmAllowOpen(true) : void submitPolicy()
          }
          disabled={saving}
          className="mt-4 inline-flex items-center gap-1.5 rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
        >
          <ShieldCheck className="h-3.5 w-3.5" />
          Apply Policy
        </button>
      </div>
      ) : (
        <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4 text-xs text-zinc-400">
          Read-only view: <span className="font-mono">tools:manage</span> permission (Admin or Owner) is required to modify tool policies.
        </div>
      )}

      <div className="overflow-x-auto rounded-lg border border-zinc-800/90 bg-[#111114]">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-zinc-800 text-zinc-400">
            <tr>
              <th className="px-4 py-2.5 font-medium">Tool</th>
              <th className="px-4 py-2.5 font-medium">Effect</th>
              <th className="px-4 py-2.5 font-medium">Call Limit</th>
              <th className="px-4 py-2.5 font-medium">Blocked Substrings</th>
              <th className="px-4 py-2.5 text-right font-medium">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-zinc-800/60">
            {policies.map((p) => (
              <tr key={p.id}>
                <td className="px-4 py-2.5 font-mono text-zinc-100">{p.tool_name}</td>
                <td className="px-4 py-2.5">
                  <StatusBadge status={p.effect} />
                </td>
                <td className="px-4 py-2.5 font-mono text-zinc-300">
                  {p.max_calls_per_run} / run
                </td>
                <td className="px-4 py-2.5 font-mono text-zinc-400">
                  {p.argument_constraints.blocked_substrings.join(", ") || "—"}
                </td>
                <td className="px-4 py-2.5 text-right">
                  {canManageTools ? (
                    <button
                      type="button"
                      onClick={() => setDeleteTarget(p.tool_name)}
                      className="inline-flex items-center gap-1 rounded border border-zinc-700 px-2 py-1 text-[11px] text-rose-300 hover:bg-rose-950/40"
                    >
                      <Trash2 className="h-3 w-3" />
                      Delete
                    </button>
                  ) : (
                    <span className="text-[11px] text-zinc-500">Read-only</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <ConfirmDialog
        open={confirmAllowOpen}
        title={`Allow tool '${selectedTool}'?`}
        description="Granting 'allow' permits the agent to invoke this built-in tool up to the configured per-run limit, enforced by backend ToolGuard."
        confirmLabel="Confirm Allow"
        loading={saving}
        onConfirm={() => void submitPolicy()}
        onCancel={() => setConfirmAllowOpen(false)}
      />

      <ConfirmDialog
        open={deleteTarget !== null}
        title={`Delete policy for '${deleteTarget}'?`}
        description="Removing this policy reverts the tool to AEGIS default-deny."
        confirmLabel="Delete Policy"
        destructive
        loading={saving}
        onConfirm={() => void confirmDelete()}
        onCancel={() => setDeleteTarget(null)}
      />
    </div>
  );
}
