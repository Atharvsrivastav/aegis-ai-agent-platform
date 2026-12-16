"use client";

export default function ConsoleError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  return (
    <div className="rounded-lg border border-rose-900/60 bg-rose-950/20 p-6">
      <h2 className="text-sm font-semibold text-rose-300">
        Console view encountered an error
      </h2>
      <p className="mt-1 font-mono text-xs text-rose-200/80">
        {error.message || "Unexpected error while loading backend data."}
      </p>
      <button
        type="button"
        onClick={reset}
        className="mt-4 rounded-md border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800"
      >
        Retry
      </button>
    </div>
  );
}
