"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { RotateCcw, Ban } from "lucide-react";
import { ConfirmDialog } from "@/components/feedback/confirm-dialog";
import { useToast } from "@/components/feedback/toast-provider";
import { AEGIS_PERMISSIONS, hasPermission } from "@/lib/auth/permissions";

export function JobActionsClient({
  jobId,
  status,
  permissions,
}: {
  jobId: string;
  status: string;
  permissions?: readonly string[];
}) {
  const router = useRouter();
  const { pushToast } = useToast();
  const [confirmAction, setConfirmAction] = useState<"cancel" | "retry" | null>(null);
  const [loading, setLoading] = useState(false);

  const hasJobsManage = permissions
    ? hasPermission(permissions, AEGIS_PERMISSIONS.JOBS_MANAGE)
    : true;
  const canCancel =
    hasJobsManage && ["queued", "scheduled", "retrying", "running"].includes(status);
  const canRetry = hasJobsManage && ["failed", "dead_letter"].includes(status);

  async function executeAction() {
    if (!confirmAction) return;
    setLoading(true);
    try {
      const res = await fetch(`/api/console/jobs/${jobId}/${confirmAction}`, {
        method: "POST",
      });
      if (!res.ok) {
        const data = (await res.json().catch(() => ({}))) as { detail?: string };
        pushToast(data.detail ?? `Job ${confirmAction} failed.`, "error");
        return;
      }
      pushToast(`Job ${confirmAction} requested.`);
      setConfirmAction(null);
      router.refresh();
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="flex items-center gap-2">
      {canRetry ? (
        <button
          type="button"
          onClick={() => setConfirmAction("retry")}
          className="inline-flex items-center gap-1.5 rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
        >
          <RotateCcw className="h-3.5 w-3.5" />
          Retry Job
        </button>
      ) : null}
      {canCancel ? (
        <button
          type="button"
          onClick={() => setConfirmAction("cancel")}
          className="inline-flex items-center gap-1.5 rounded border border-rose-800/70 bg-rose-950/30 px-3 py-1.5 text-xs font-medium text-rose-200 hover:bg-rose-950/60"
        >
          <Ban className="h-3.5 w-3.5" />
          Cancel Job
        </button>
      ) : null}

      <ConfirmDialog
        open={confirmAction !== null}
        title={confirmAction === "cancel" ? "Cancel Job?" : "Retry Job?"}
        description={
          confirmAction === "cancel"
            ? "Queued/retrying jobs cancel immediately; running jobs receive a cooperative cancellation signal."
            : "This resets attempt counters and re-enqueues the job for worker execution."
        }
        confirmLabel={confirmAction === "cancel" ? "Confirm Cancel" : "Confirm Retry"}
        destructive={confirmAction === "cancel"}
        loading={loading}
        onConfirm={() => void executeAction()}
        onCancel={() => setConfirmAction(null)}
      />
    </div>
  );
}
