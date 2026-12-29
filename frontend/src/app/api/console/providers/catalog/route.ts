import { NextResponse } from "next/server";
import { getProviderCatalog } from "@/lib/api/providers.api";
import { handleBffError, requireConsoleApiAuth } from "@/lib/auth/bff";

export async function GET(request: Request): Promise<NextResponse> {
  const authErr = await requireConsoleApiAuth(request);
  if (authErr) return authErr;

  try {
    const catalog = await getProviderCatalog();
    return NextResponse.json(catalog, { status: 200 });
  } catch (err) {
    return handleBffError(err);
  }
}
