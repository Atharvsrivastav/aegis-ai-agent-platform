import { NextResponse } from "next/server";
import { recoverEvaluationRun } from "@/lib/api/evaluations.api";
import { handleBffError, requireConsoleApiAuth } from "@/lib/auth/bff";

export async function POST(
  _request: Request,
  context: { params: Promise<{ id: string }> },
): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth();
  if (authErr) return authErr;

  try {
    const { id } = await context.params;
    const run = await recoverEvaluationRun(id);
    return NextResponse.json(run, { status: 200 });
  } catch (err) {
    return handleBffError(err);
  }
}
