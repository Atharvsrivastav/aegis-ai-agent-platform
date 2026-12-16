import { NextResponse } from "next/server";
import { z } from "zod";
import { deleteAgentToolPolicy, upsertAgentToolPolicy } from "@/lib/api/tools.api";
import {
  handleBffError,
  parseBoundedJson,
  requireConsoleApiAuth,
} from "@/lib/auth/bff";

const upsertSchema = z.object({
  agent_id: z.string().uuid(),
  tool_name: z.string().min(1).max(64),
  effect: z.enum(["allow", "deny"]),
  is_active: z.boolean().default(true),
  max_calls_per_run: z.number().int().min(1).max(50).default(5),
  argument_constraints: z
    .object({
      blocked_substrings: z.array(z.string()).default([]),
      max_arg_bytes: z.number().int().min(64).max(32768).default(4096),
    })
    .optional(),
});

const deleteSchema = z.object({
  agent_id: z.string().uuid(),
  tool_name: z.string().min(1).max(64),
});

export async function PUT(request: Request): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;

  try {
    const bodyRes = await parseBoundedJson(request);
    if (!bodyRes.ok) return bodyRes.response;
    const parsed = upsertSchema.safeParse(bodyRes.data);
    if (!parsed.success) {
      return NextResponse.json(
        { detail: parsed.error.issues[0]?.message ?? "Invalid policy payload." },
        { status: 422 },
      );
    }
    const { agent_id, tool_name, ...body } = parsed.data;
    const policy = await upsertAgentToolPolicy(agent_id, tool_name, body);
    return NextResponse.json(policy, { status: 200 });
  } catch (err) {
    return handleBffError(err);
  }
}

export async function DELETE(request: Request): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;

  try {
    const bodyRes = await parseBoundedJson(request);
    if (!bodyRes.ok) return bodyRes.response;
    const parsed = deleteSchema.safeParse(bodyRes.data);
    if (!parsed.success) {
      return NextResponse.json(
        { detail: parsed.error.issues[0]?.message ?? "Invalid delete payload." },
        { status: 422 },
      );
    }
    await deleteAgentToolPolicy(parsed.data.agent_id, parsed.data.tool_name);
    return new NextResponse(null, { status: 204 });
  } catch (err) {
    return handleBffError(err);
  }
}
