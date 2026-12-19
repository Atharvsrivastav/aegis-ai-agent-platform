import { NextResponse } from "next/server";
import { z } from "zod";
import { addDatasetCase } from "@/lib/api/evaluations.api";
import {
  handleBffError,
  parseBoundedJson,
  requireConsoleApiAuth,
  validateUuidParam,
} from "@/lib/auth/bff";

const caseSchema = z.object({
  case_key: z.string().min(1).max(120),
  input_prompt: z.string().min(1).max(32000),
  input_context: z.record(z.string(), z.unknown()).default({}),
  expected_output: z.record(z.string(), z.unknown()).nullable().optional(),
  assertions: z.record(z.string(), z.unknown()).default({}),
});

export async function POST(
  request: Request,
  context: { params: Promise<{ id: string }> },
): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;

  try {
    const { id } = await context.params;
    const uuidErr = validateUuidParam(id);
    if (uuidErr) return uuidErr;
    const bodyRes = await parseBoundedJson(request);
    if (!bodyRes.ok) return bodyRes.response;
    const parsed = caseSchema.safeParse(bodyRes.data);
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
