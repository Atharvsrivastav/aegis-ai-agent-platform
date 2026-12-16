"use client";

import { useState } from "react";
import { ChevronDown, ChevronRight, Copy, Check } from "lucide-react";
import { StatusBadge } from "@/components/ui/status-badge";
import { useToast } from "@/components/feedback/toast-provider";
import { formatDateTime, formatDurationMs } from "@/lib/utils";
import type { ExecutionSpan } from "@/types/aegis";

interface SpanNode {
  span: ExecutionSpan;
  children: SpanNode[];
}

function buildSpanTree(spans: ExecutionSpan[]): SpanNode[] {
  const byId = new Map<string, SpanNode>();
  const roots: SpanNode[] = [];

  for (const span of spans) {
    byId.set(span.span_id, { span, children: [] });
  }
  for (const span of spans) {
    const node = byId.get(span.span_id)!;
    if (span.parent_span_id && byId.has(span.parent_span_id)) {
      byId.get(span.parent_span_id)!.children.push(node);
    } else {
      roots.push(node);
    }
  }
  return roots;
}

function SpanTreeRow({
  node,
  depth,
  selectedId,
  onSelect,
  totalDurationMs,
}: {
  node: SpanNode;
  depth: number;
  selectedId: string | null;
  onSelect: (span: ExecutionSpan) => void;
  totalDurationMs: number;
}) {
  const [expanded, setExpanded] = useState(true);
  const hasChildren = node.children.length > 0;
  const pct =
    totalDurationMs > 0
      ? Math.min(100, Math.max(4, (node.span.duration_ms / totalDurationMs) * 100))
      : 100;

  return (
    <div>
      <button
        type="button"
        onClick={() => onSelect(node.span)}
        className={`flex w-full items-center justify-between border-b border-zinc-800/60 px-3 py-2 text-left text-xs transition-colors hover:bg-zinc-900/70 ${
          selectedId === node.span.span_id ? "bg-indigo-950/30" : ""
        }`}
        style={{ paddingLeft: `${12 + depth * 18}px` }}
      >
        <div className="flex min-w-0 items-center gap-2">
          {hasChildren ? (
            <span
              role="button"
              tabIndex={0}
              onClick={(e) => {
                e.stopPropagation();
                setExpanded((v) => !v);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.stopPropagation();
                  setExpanded((v) => !v);
                }
              }}
              className="text-zinc-400 hover:text-zinc-100"
            >
              {expanded ? (
                <ChevronDown className="h-3.5 w-3.5" />
              ) : (
                <ChevronRight className="h-3.5 w-3.5" />
              )}
            </span>
          ) : (
            <span className="inline-block w-3.5" />
          )}
          <span className="truncate font-mono text-zinc-100">
            {node.span.operation_name}
          </span>
          <StatusBadge status={node.span.status} />
        </div>
        <div className="ml-3 flex shrink-0 items-center gap-3">
          <div className="hidden h-1.5 w-24 overflow-hidden rounded bg-zinc-800 sm:block">
            <div
              className="h-full bg-indigo-500"
              style={{ width: `${pct}%` }}
            />
          </div>
          <span className="w-16 text-right font-mono text-zinc-400">
            {formatDurationMs(node.span.duration_ms)}
          </span>
        </div>
      </button>
      {expanded
        ? node.children.map((child) => (
            <SpanTreeRow
              key={child.span.span_id}
              node={child}
              depth={depth + 1}
              selectedId={selectedId}
              onSelect={onSelect}
              totalDurationMs={totalDurationMs}
            />
          ))
        : null}
    </div>
  );
}

export function TraceTreeViewer({
  traceId,
  spans,
  totalDurationMs,
}: {
  traceId: string;
  spans: ExecutionSpan[];
  totalDurationMs: number;
}) {
  const { pushToast } = useToast();
  const [selected, setSelected] = useState<ExecutionSpan | null>(spans[0] ?? null);
  const [copied, setCopied] = useState(false);

  const roots = buildSpanTree(spans);

  async function copyTraceId() {
    await navigator.clipboard.writeText(traceId);
    setCopied(true);
    pushToast("Trace ID copied to clipboard.");
    setTimeout(() => setCopied(false), 1500);
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between rounded-lg border border-zinc-800/90 bg-[#111114] px-4 py-2.5 text-xs">
        <div className="font-mono text-zinc-300">
          trace_id: <span className="text-zinc-100">{traceId}</span>
        </div>
        <button
          type="button"
          onClick={copyTraceId}
          className="inline-flex items-center gap-1.5 rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1 text-xs text-zinc-200 hover:bg-zinc-800"
        >
          {copied ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5" />}
          Copy Trace ID
        </button>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="overflow-hidden rounded-lg border border-zinc-800/90 bg-[#111114] lg:col-span-2">
          <div className="border-b border-zinc-800 px-4 py-2.5 text-xs font-medium text-zinc-300">
            Execution Span Hierarchy ({spans.length} spans)
          </div>
          {roots.length > 0 ? (
            <div>
              {roots.map((node) => (
                <SpanTreeRow
                  key={node.span.span_id}
                  node={node}
                  depth={0}
                  selectedId={selected?.span_id ?? null}
                  onSelect={setSelected}
                  totalDurationMs={totalDurationMs}
                />
              ))}
            </div>
          ) : (
            <p className="p-4 text-xs text-zinc-400">No spans recorded for this trace.</p>
          )}
        </div>

        <div className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
          <h2 className="text-sm font-medium text-zinc-200">Span Inspector</h2>
          {selected ? (
            <div className="mt-3 space-y-2.5 text-xs">
              <div>
                <span className="text-zinc-400">Operation</span>
                <p className="font-mono text-zinc-100">{selected.operation_name}</p>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <span className="text-zinc-400">Duration</span>
                  <p className="font-mono text-zinc-200">
                    {formatDurationMs(selected.duration_ms)}
                  </p>
                </div>
                <div>
                  <span className="text-zinc-400">Status</span>
                  <div className="mt-0.5">
                    <StatusBadge status={selected.status} />
                  </div>
                </div>
              </div>
              <div>
                <span className="text-zinc-400">Start / End</span>
                <p className="font-mono text-[11px] text-zinc-300">
                  {formatDateTime(selected.started_at)} → {formatDateTime(selected.ended_at)}
                </p>
              </div>
              <div>
                <span className="text-zinc-400">Metadata</span>
                <pre className="mt-1 overflow-x-auto rounded border border-zinc-800 bg-[#09090b] p-2.5 font-mono text-[11px] text-zinc-300">
                  {JSON.stringify(selected.metadata, null, 2)}
                </pre>
              </div>
            </div>
          ) : (
            <p className="mt-2 text-xs text-zinc-400">Select a span to inspect metadata.</p>
          )}
        </div>
      </div>
    </div>
  );
}
