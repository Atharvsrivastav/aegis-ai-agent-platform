import { NextResponse } from "next/server";
import { z } from "zod";
import { aegisFetch } from "@/lib/api/client";
import {
  handleBffError,
  parseBoundedJson,
  requireConsoleApiAuth,
} from "@/lib/auth/bff";
import type { OrganizationMember } from "@/types/aegis";

const membershipIdSchema = z.string().uuid();

const updateMemberSchema = z
  .object({
    role: z.enum(["owner", "admin", "developer", "viewer"]).optional(),
    status: z.enum(["active", "suspended", "revoked"]).optional(),
  })
  .strict()
  .refine((val) => val.role !== undefined || val.status !== undefined, {
    message: "At least one of role or status is required.",
  });

export async function PATCH(
  request: Request,
  context: { params: Promise<{ membershipId: string }> },
): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;

  const { membershipId } = await context.params;
  if (!membershipIdSchema.safeParse(membershipId).success) {
    return NextResponse.json({ detail: "Invalid membership ID." }, { status: 422 });
  }

  try {
    const bodyRes = await parseBoundedJson(request, 4096);
    if (!bodyRes.ok) return bodyRes.response;

    const parsed = updateMemberSchema.safeParse(bodyRes.data);
    if (!parsed.success) {
      return NextResponse.json(
        { detail: "Valid role or status update is required." },
        { status: 422 },
      );
    }

    const updated = await aegisFetch<OrganizationMember>(
      `/api/v1/organizations/current/members/${membershipId}`,
      {
        method: "PATCH",
        body: parsed.data,
      },
    );
    return NextResponse.json(updated, { status: 200 });
  } catch (err) {
    return handleBffError(err);
  }
}

export async function DELETE(
  request: Request,
  context: { params: Promise<{ membershipId: string }> },
): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;

  const { membershipId } = await context.params;
  if (!membershipIdSchema.safeParse(membershipId).success) {
    return NextResponse.json({ detail: "Invalid membership ID." }, { status: 422 });
  }

  try {
    await aegisFetch<void>(
      `/api/v1/organizations/current/members/${membershipId}`,
      { method: "DELETE" },
    );
    return new NextResponse(null, { status: 204 });
  } catch (err) {
    return handleBffError(err);
  }
}
