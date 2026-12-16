import { NextResponse } from "next/server";
import { recoverEvaluationRun } from "@/lib/api/evaluations.api";
import {
  handleBffError,
  requireConsoleApiAuth,
  validateUuidParam,
} from "@/lib/auth/bff";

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
    const run = await recoverEvaluationRun(id);
    return NextResponse.json(run, { status: 200 });
  } catch (err) {
    return handleBffError(err);
  }
}
