import { NextResponse } from "next/server";
import { z } from "zod";
import { aegisFetch } from "@/lib/api/client";
import {
  handleBffError,
  parseBoundedJson,
  requireConsoleApiAuth,
} from "@/lib/auth/bff";

const createRuleSchema = z.object({
  name: z.string().min(1).max(120),
  metric_type: z.enum(["cost_budget_usd", "error_rate", "eval_score_drop", "worker_stale"]),
  threshold: z.union([z.number().nonnegative(), z.string().min(1)]),
  currency: z.string().length(3).optional(),
  window_mode: z.enum(["rolling", "utc_calendar_day", "utc_calendar_month"]).default("rolling"),
  window_minutes: z.number().int().min(1).max(44640).default(60),
  evaluation_interval_seconds: z.number().int().min(60).max(86400).default(300),
  cooldown_minutes: z.number().int().min(0).max(10080).default(60),
  min_sample_size: z.number().int().min(1).max(100000).default(10),
  webhook_url: z.string().max(512).optional(),
  webhook_secret: z.string().min(8).max(256).optional(),
});

export async function GET(request: Request): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;
  try {
    const data = await aegisFetch("/api/v1/alerts/rules");
    return NextResponse.json(data, { status: 200 });
  } catch (err) {
    return handleBffError(err);
  }
}

export async function POST(request: Request): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;
  try {
    const bodyRes = await parseBoundedJson(request, 16384);
    if (!bodyRes.ok) return bodyRes.response;
    const parsed = createRuleSchema.safeParse(bodyRes.data);
    if (!parsed.success) {
      return NextResponse.json(
        { detail: parsed.error.issues[0]?.message ?? "Invalid alert rule payload." },
        { status: 422 },
      );
    }
    const created = await aegisFetch("/api/v1/alerts/rules", {
      method: "POST",
      body: parsed.data,
    });
    return NextResponse.json(created, { status: 201 });
  } catch (err) {
    return handleBffError(err);
  }
}
