import { NextResponse } from "next/server";
import { z } from "zod";
import {
  deleteProviderConnection,
  updateProviderConnection,
} from "@/lib/api/providers.api";
import {
  handleBffError,
  parseBoundedJson,
  requireConsoleApiAuth,
  validateUuidParam,
} from "@/lib/auth/bff";

const updateConnectionSchema = z.object({
  name: z.string().min(1).max(120).optional(),
  credentials: z.record(z.string(), z.string()).optional(),
  config: z.record(z.string(), z.unknown()).optional(),
});

export async function PATCH(
  request: Request,
  context: { params: Promise<{ id: string }> },
): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;

  try {
    const { id } = await context.params;
    const uuidErr = validateUuidParam(id);
    if (uuidErr) return uuidErr;
    const bodyRes = await parseBoundedJson(request);
    if (!bodyRes.ok) return bodyRes.response;
    const parsed = updateConnectionSchema.safeParse(bodyRes.data);
    if (!parsed.success) {
      return NextResponse.json(
        {
          detail:
            parsed.error.issues[0]?.message ?? "Invalid provider update payload.",
        },
        { status: 422 },
      );
    }
    const updated = await updateProviderConnection(id, parsed.data);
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

  try {
    const { id } = await context.params;
    const uuidErr = validateUuidParam(id);
    if (uuidErr) return uuidErr;
    await deleteProviderConnection(id);
    return new NextResponse(null, { status: 204 });
  } catch (err) {
    return handleBffError(err);
  }
}
