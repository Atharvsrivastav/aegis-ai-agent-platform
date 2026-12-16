import { NextResponse } from "next/server";
import { getVerifiedSession } from "@/lib/auth/session";

export async function GET(): Promise<NextResponse> {
  const session = await getVerifiedSession();
  if (!session) {
    return NextResponse.json({ detail: "Unauthorized." }, { status: 401 });
  }
  return NextResponse.json(session, { status: 200 });
}
