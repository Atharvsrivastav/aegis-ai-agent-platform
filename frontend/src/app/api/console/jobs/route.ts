import { NextResponse } from "next/server";
import { z } from "zod";
import { submitJob } from "@/lib/api/jobs.api";
import {
  handleBffError,
  parseBoundedJson,
  requireConsoleApiAuth,
} from "@/lib/auth/bff";

const jobSchema = z.object({
  job_type: z.enum(["agent_execution", "evaluation_execution"]),
  payload: z.record(z.string(), z.unknown()),
  priority: z.number().int().min(-100).max(100).optional(),
  max_attempts: z.number().int().min(1).max(10).optional(),
  idempotency_key: z.string().min(1).max(128).optional(),
});

export async function POST(request: Request): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;

  try {
    const bodyRes = await parseBoundedJson(request);
    if (!bodyRes.ok) return bodyRes.response;
    const parsed = jobSchema.safeParse(bodyRes.data);
    if (!parsed.success) {
      return NextResponse.json(
        { detail: parsed.error.issues[0]?.message ?? "Invalid job payload." },
        { status: 422 },
      );
    }
    const job = await submitJob(parsed.data);
    return NextResponse.json(job, { status: 202 });
  } catch (err) {
    return handleBffError(err);
  }
}
