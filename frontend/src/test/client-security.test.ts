import fs from "node:fs";
import path from "node:path";
import { describe, expect, it, vi } from "vitest";
import { aegisFetch, AegisApiError } from "@/lib/api/client";

function collectSourceFiles(dir: string): string[] {
  const entries = fs.readdirSync(dir, { withFileTypes: true });
  const files: string[] = [];
  for (const entry of entries) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      files.push(...collectSourceFiles(full));
    } else if (/\.(ts|tsx)$/.test(entry.name) && !entry.name.endsWith(".test.ts")) {
      files.push(full);
    }
  }
  return files;
}

describe("frontend security boundary", () => {
  it("never references NEXT_PUBLIC_ secret env vars in source code", () => {
    const srcRoot = path.resolve(__dirname, "..");
    const files = collectSourceFiles(srcRoot);
    for (const file of files) {
      const content = fs.readFileSync(file, "utf8");
      expect(content).not.toMatch(/NEXT_PUBLIC_.*(API_KEY|SECRET|PASSWORD|TOKEN)/i);
    }
  });

  it("fails closed when AEGIS_API_KEY is missing and injects X-API-Key server-side", async () => {
    const orig = process.env.AEGIS_API_KEY;
    delete process.env.AEGIS_API_KEY;
    await expect(aegisFetch("/api/v1/agents")).rejects.toBeInstanceOf(AegisApiError);

    process.env.AEGIS_API_KEY = "server-only-key";
    const mockFetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ items: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", mockFetch);

    await aegisFetch("/api/v1/agents");
    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [, init] = mockFetch.mock.calls[0] as [string, RequestInit];
    expect((init.headers as Record<string, string>)["X-API-Key"]).toBe("server-only-key");

    vi.unstubAllGlobals();
    process.env.AEGIS_API_KEY = orig;
  });
});
