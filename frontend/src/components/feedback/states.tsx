import type { LucideIcon } from "lucide-react";

export function EmptyState({
  icon: Icon,
  title,
  description,
  action,
}: {
  icon: LucideIcon;
  title: string;
  description: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center rounded-lg border border-dashed border-zinc-800 bg-[#111114] px-6 py-12 text-center">
      <Icon className="mb-3 h-7 w-7 text-zinc-500" />
      <h3 className="text-sm font-medium text-zinc-200">{title}</h3>
      <p className="mt-1 max-w-md text-xs text-zinc-400">{description}</p>
      {action ? <div className="mt-4">{action}</div> : null}
    </div>
  );
}

export function ErrorBanner({
  title = "Backend request failed",
  detail,
}: {
  title?: string;
  detail: string;
}) {
  return (
    <div
      role="alert"
      className="rounded-lg border border-rose-900/60 bg-rose-950/20 px-4 py-3 text-sm text-rose-200"
    >
      <p className="font-medium text-rose-300">{title}</p>
      <p className="mt-0.5 font-mono text-xs text-rose-200/80">{detail}</p>
    </div>
  );
}
