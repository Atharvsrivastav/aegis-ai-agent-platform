import { describe, expect, it } from "vitest";
import {
  formatDurationMs,
  formatEstimatedCost,
  formatTokens,
  truncateId,
} from "@/lib/utils";

describe("formatting utilities", () => {
  it("distinguishes null/unknown from zero", () => {
    expect(formatDurationMs(null)).toBe("Unknown");
    expect(formatDurationMs(0)).toBe("0ms");
    expect(formatDurationMs(1500)).toBe("1.50s");

    expect(formatTokens(null)).toBe("Unknown");
    expect(formatTokens(0)).toBe("0");
    expect(formatTokens(1250)).toBe("1,250");

    expect(formatEstimatedCost(null, "USD")).toBe("Unpriced");
    expect(formatEstimatedCost("0.000000", "USD")).toBe("0.000000 USD (est.)");
    expect(formatEstimatedCost("0.123456", "EUR")).toBe("0.123456 EUR (est.)");

    expect(truncateId("abcdef123456", 6)).toBe("abcdef");
    expect(truncateId(null)).toBe("—");
  });
});
