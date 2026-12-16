import { NextResponse } from "next/server";
import { z } from "zod";
import { executeAgentRunSync } from "@/lib/api/agents.api";
import { handleBffError, requireConsoleApiAuth } from "@/lib/auth/bff";

const runSchema = z.object({
  agent_id: z.string().uuid(),
  input: z.object({
    prompt: z.string().min(1).max(32000),
    context: z.record(z.unknown()).default({}),
  }),
});

export async function POST(request: Request): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth();
  if (authErr) return authErr;

  try {
    const parsed = runSchema.safeParse(await request.json());
    if (!parsed.success) {
      return NextResponse.json(
        { detail: parsed.error.issues[0]?.message ?? "Invalid run request." },
        { status: 422 },
      );
    }
    const run = await executeAgentRunSync(parsed.data);
    return NextResponse.json(run, { status: 201 });
  } catch (err) {
    return handleBffError(err);
  }
}
