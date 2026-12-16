import { NextResponse } from "next/server";
import { z } from "zod";
import { addDatasetCase } from "@/lib/api/evaluations.api";
import { handleBffError, requireConsoleApiAuth } from "@/lib/auth/bff";

const caseSchema = z.object({
  case_key: z.string().min(1).max(120),
  input_prompt: z.string().min(1).max(32000),
  input_context: z.record(z.unknown()).default({}),
  expected_output: z.record(z.unknown()).nullable().optional(),
  assertions: z.record(z.unknown()).default({}),
});

export async function POST(
  request: Request,
  context: { params: Promise<{ id: string }> },
): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth();
  if (authErr) return authErr;

  try {
    const { id } = await context.params;
    const parsed = caseSchema.safeParse(await request.json());
    if (!parsed.success) {
      return NextResponse.json(
        { detail: parsed.error.issues[0]?.message ?? "Invalid case payload." },
        { status: 422 },
      );
    }
    const created = await addDatasetCase(id, parsed.data);
    return NextResponse.json(created, { status: 201 });
  } catch (err) {
    return handleBffError(err);
  }
}
