import { NextResponse } from "next/server";
import { z } from "zod";
import { aegisFetch } from "@/lib/api/client";
import {
  handleBffError,
  parseBoundedJson,
  requireConsoleApiAuth,
} from "@/lib/auth/bff";
import type { OrganizationDetail } from "@/types/aegis";

const updateOrgSchema = z
  .object({
    name: z.string().trim().min(2).max(120),
  })
  .strict();

export async function GET(request: Request): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;

  try {
    const data = await aegisFetch<OrganizationDetail>("/api/v1/organizations/current");
    return NextResponse.json(data, { status: 200 });
  } catch (err) {
    return handleBffError(err);
  }
}

export async function PATCH(request: Request): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;

  try {
    const bodyRes = await parseBoundedJson(request, 4096);
    if (!bodyRes.ok) return bodyRes.response;

    const parsed = updateOrgSchema.safeParse(bodyRes.data);
    if (!parsed.success) {
      return NextResponse.json(
        { detail: "Organization name must be between 2 and 120 characters." },
        { status: 422 },
      );
    }

    const updated = await aegisFetch<OrganizationDetail>("/api/v1/organizations/current", {
      method: "PATCH",
      body: parsed.data,
    });
    return NextResponse.json(updated, { status: 200 });
  } catch (err) {
    return handleBffError(err);
  }
}
