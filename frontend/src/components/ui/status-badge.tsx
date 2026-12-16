import { cn } from "@/lib/utils";

const STATUS_STYLES: Record<string, string> = {
  ok: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  ready: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  healthy: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  completed: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  succeeded: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  allowed: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  allow: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  passed: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",

  running: "border-indigo-500/30 bg-indigo-500/10 text-indigo-300",
  queued: "border-sky-500/30 bg-sky-500/10 text-sky-300",
  scheduled: "border-sky-500/30 bg-sky-500/10 text-sky-300",
  pending: "border-zinc-700 bg-zinc-800/70 text-zinc-300",

  retrying: "border-amber-500/30 bg-amber-500/10 text-amber-300",
  partial_failure: "border-amber-500/30 bg-amber-500/10 text-amber-300",
  degraded: "border-amber-500/30 bg-amber-500/10 text-amber-300",
  timed_out: "border-amber-500/30 bg-amber-500/10 text-amber-300",

  failed: "border-rose-500/30 bg-rose-500/10 text-rose-300",
  dead_letter: "border-rose-500/40 bg-rose-500/15 text-rose-300",
  denied: "border-rose-500/30 bg-rose-500/10 text-rose-300",
  deny: "border-rose-500/30 bg-rose-500/10 text-rose-300",
  unavailable: "border-rose-500/30 bg-rose-500/10 text-rose-300",
  unhealthy: "border-rose-500/30 bg-rose-500/10 text-rose-300",

  cancelled: "border-zinc-700 bg-zinc-800/80 text-zinc-400",
  stopped: "border-zinc-700 bg-zinc-800/80 text-zinc-400",
};

export function StatusBadge({
  status,
  className,
}: {
  status: string;
  className?: string;
}) {
  const normalized = status.toLowerCase();
  const style =
    STATUS_STYLES[normalized] ??
    "border-zinc-700 bg-zinc-800/80 text-zinc-300";

  return (
    <span
      className={cn(
        "inline-flex items-center rounded border px-2 py-0.5 font-mono text-[11px] font-medium tracking-tight",
        style,
        className,
      )}
    >
      {status}
    </span>
  );
}
