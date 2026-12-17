import { NextResponse } from "next/server";
import { z } from "zod";
import { aegisFetch } from "@/lib/api/client";
import {
  handleBffError,
  parseBoundedJson,
  requireConsoleApiAuth,
} from "@/lib/auth/bff";
import type {
  OrganizationMember,
  OrganizationMemberList,
} from "@/types/aegis";

const addMemberSchema = z
  .object({
    email: z.string().trim().email().max(320),
    role: z.enum(["owner", "admin", "developer", "viewer"]).default("developer"),
  })
  .strict();

export async function GET(request: Request): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;

  try {
    const data = await aegisFetch<OrganizationMemberList>(
      "/api/v1/organizations/current/members",
    );
    return NextResponse.json(data, { status: 200 });
  } catch (err) {
    return handleBffError(err);
  }
}

export async function POST(request: Request): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;

  try {
    const bodyRes = await parseBoundedJson(request, 4096);
    if (!bodyRes.ok) return bodyRes.response;

    const parsed = addMemberSchema.safeParse(bodyRes.data);
    if (!parsed.success) {
      return NextResponse.json(
        { detail: "Valid email and organization role are required." },
        { status: 422 },
      );
    }

    const created = await aegisFetch<OrganizationMember>(
      "/api/v1/organizations/current/members",
      {
        method: "POST",
        body: parsed.data,
      },
    );
    return NextResponse.json(created, { status: 201 });
  } catch (err) {
    return handleBffError(err);
  }
}
