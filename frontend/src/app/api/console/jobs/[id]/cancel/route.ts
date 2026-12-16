import { NextResponse } from "next/server";
import { cancelJob } from "@/lib/api/jobs.api";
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
    const job = await cancelJob(id);
    return NextResponse.json(job, { status: 200 });
  } catch (err) {
    return handleBffError(err);
  }
}
