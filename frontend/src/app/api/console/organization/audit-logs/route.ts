import { NextResponse } from "next/server";
import { aegisFetch } from "@/lib/api/client";
import { handleBffError, requireConsoleApiAuth } from "@/lib/auth/bff";
import type { SecurityAuditLogList } from "@/types/aegis";

export async function GET(request: Request): Promise<NextResponse> {
  const authError = await requireConsoleApiAuth(request);
  if (authError) {
    return authError;
  }
  try {
    const { searchParams } = new URL(request.url);
    const params = new URLSearchParams();
    for (const key of ["event_type", "start_at", "end_at", "limit", "offset"]) {
      const value = searchParams.get(key);
      if (value && value.trim().length > 0) {
        params.set(key, value.trim());
      }
    }
    const qs = params.toString();
    const path = `/api/v1/organizations/current/audit-logs${qs ? `?${qs}` : ""}`;
    const data = await aegisFetch<SecurityAuditLogList>(path);
    return NextResponse.json(data, { status: 200 });
  } catch (err) {
    return handleBffError(err);
  }
}
