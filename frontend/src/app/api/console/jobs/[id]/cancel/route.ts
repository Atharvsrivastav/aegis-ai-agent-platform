import { NextResponse } from "next/server";
import { cancelJob } from "@/lib/api/jobs.api";
import { handleBffError, requireConsoleApiAuth } from "@/lib/auth/bff";

export async function POST(
  _request: Request,
  context: { params: Promise<{ id: string }> },
): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth();
  if (authErr) return authErr;

  try {
    const { id } = await context.params;
    const job = await cancelJob(id);
    return NextResponse.json(job, { status: 200 });
  } catch (err) {
    return handleBffError(err);
  }
}
