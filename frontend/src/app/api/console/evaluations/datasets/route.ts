import { NextResponse } from "next/server";
import { z } from "zod";
import { createDataset } from "@/lib/api/evaluations.api";
import { handleBffError, requireConsoleApiAuth } from "@/lib/auth/bff";

const dsSchema = z.object({
  name: z.string().min(1).max(120),
  description: z.string().max(2000).nullable().optional(),
});

export async function POST(request: Request): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth();
  if (authErr) return authErr;

  try {
    const parsed = dsSchema.safeParse(await request.json());
    if (!parsed.success) {
      return NextResponse.json(
        { detail: parsed.error.issues[0]?.message ?? "Invalid dataset payload." },
        { status: 422 },
      );
    }
    const ds = await createDataset(parsed.data);
    return NextResponse.json(ds, { status: 201 });
  } catch (err) {
    return handleBffError(err);
  }
}
