import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ConfirmDialog } from "@/components/feedback/confirm-dialog";
import { StatusBadge } from "@/components/ui/status-badge";
import { TraceTreeViewer } from "@/features/observability/trace-tree-viewer";

describe("console UI components", () => {
  it("renders status badges accurately", () => {
    render(<StatusBadge status="dead_letter" />);
    expect(screen.getByText("dead_letter")).toBeInTheDocument();
  });

  it("renders hierarchical TraceTreeViewer and switches selected span", () => {
    render(
      <TraceTreeViewer
        traceId="tr-1234567890"
        totalDurationMs={120}
        spans={[
          {
            id: "1",
            span_id: "s1",
            parent_span_id: null,
            trace_id: "tr-1234567890",
            operation_name: "agent_execution",
            started_at: "2026-12-17T00:00:00Z",
            ended_at: "2026-12-17T00:00:01Z",
            duration_ms: 120,
            status: "ok",
            metadata: { provider: "test" },
          },
          {
            id: "2",
            span_id: "s2",
            parent_span_id: "s1",
            trace_id: "tr-1234567890",
            operation_name: "tool_invocation:echo",
            started_at: "2026-12-17T00:00:00Z",
            ended_at: "2026-12-17T00:00:00Z",
            duration_ms: 15,
            status: "ok",
            metadata: { tool: "echo" },
          },
        ]}
      />,
    );

    expect(screen.getAllByText("agent_execution").length).toBeGreaterThanOrEqual(1);
    const toolSpan = screen.getByText("tool_invocation:echo");
    fireEvent.click(toolSpan);
    expect(screen.getByText(/"tool": "echo"/)).toBeInTheDocument();
  });

  it("handles ConfirmDialog cancel and confirm callbacks", () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    render(
      <ConfirmDialog
        open
        title="Cancel Job?"
        description="Confirm action"
        onConfirm={onConfirm}
        onCancel={onCancel}
      />,
    );

    fireEvent.click(screen.getByText("Confirm"));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByText("Cancel"));
    expect(onCancel).toHaveBeenCalledTimes(1);
  });
});
