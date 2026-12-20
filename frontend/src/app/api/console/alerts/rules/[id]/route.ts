import { NextResponse } from "next/server";
import { z } from "zod";
import { aegisFetch } from "@/lib/api/client";
import {
  handleBffError,
  parseBoundedJson,
  requireConsoleApiAuth,
} from "@/lib/auth/bff";

const ruleIdSchema = z.guid();

const updateRuleSchema = z
  .object({
    name: z.string().min(1).max(120).optional(),
    threshold: z.union([z.number().nonnegative(), z.string().min(1)]).optional(),
    is_active: z.boolean().optional(),
    cooldown_minutes: z.number().int().min(0).max(10080).optional(),
  })
  .strict();

export async function PATCH(
  request: Request,
  context: { params: Promise<{ id: string }> },
): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;
  const { id } = await context.params;
  if (!ruleIdSchema.safeParse(id).success) {
    return NextResponse.json({ detail: "Invalid alert rule ID." }, { status: 422 });
  }
  try {
    const bodyRes = await parseBoundedJson(request, 8192);
    if (!bodyRes.ok) return bodyRes.response;
    const parsed = updateRuleSchema.safeParse(bodyRes.data);
    if (!parsed.success) {
      return NextResponse.json(
        { detail: parsed.error.issues[0]?.message ?? "Invalid alert rule update." },
        { status: 422 },
      );
    }
    const updated = await aegisFetch(`/api/v1/alerts/rules/${id}`, {
      method: "PATCH",
      body: parsed.data,
    });
    return NextResponse.json(updated, { status: 200 });
  } catch (err) {
    return handleBffError(err);
  }
}

export async function DELETE(
  request: Request,
  context: { params: Promise<{ id: string }> },
): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;
  const { id } = await context.params;
  if (!ruleIdSchema.safeParse(id).success) {
    return NextResponse.json({ detail: "Invalid alert rule ID." }, { status: 422 });
  }
  try {
    await aegisFetch(`/api/v1/alerts/rules/${id}`, { method: "DELETE" });
    return new NextResponse(null, { status: 204 });
  } catch (err) {
    return handleBffError(err);
  }
}
