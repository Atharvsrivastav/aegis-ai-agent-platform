import crypto from "node:crypto";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { aegisFetch } from "@/lib/api/client";
import {
  getAccessSecret,
  hashSessionId,
  parseAndVerifySessionToken,
  SESSION_COOKIE_NAME,
  SESSION_TTL_SECONDS,
  signToken,
  type SessionPayload,
} from "@/lib/auth/token";

export {
  hashSessionId,
  parseAndVerifySessionToken,
  SESSION_COOKIE_NAME,
  SESSION_TTL_SECONDS,
};

export interface OrganizationSummary {
  id: string;
  name: string;
  slug: string;
  status: string;
  role: string;
  membership_status: string;
  is_legacy: boolean;
}

export interface UserAuthSession {
  user: {
    id: string;
    email: string;
    full_name: string;
    status: string;
    email_verified_at: string | null;
    last_login_at: string | null;
    created_at: string;
  };
  active_organization_id: string | null;
  active_organization: OrganizationSummary | null;
  organizations: OrganizationSummary[];
  permissions: string[];
  expires_at: string;
}

export function isConsoleAuthConfigured(): boolean {
  return getAccessSecret() !== null && Boolean(process.env.AEGIS_API_KEY?.trim());
}

export function verifyOperatorPassphrase(candidate: string): boolean {
  const secret = getAccessSecret();
  if (!secret || !candidate) return false;
  const a = Buffer.from(candidate, "utf8");
  const b = Buffer.from(secret, "utf8");
  if (a.length !== b.length) return false;
  return crypto.timingSafeEqual(a, b);
}

export function hashClientIp(rawIp: string): string {
  const secret = getAccessSecret();
  if (!secret) {
    throw new Error("Console access secret is not configured.");
  }
  return crypto.createHmac("sha256", secret).update(rawIp, "utf8").digest("hex");
}

export function createSessionToken(jti?: string): {
  token: string;
  jti: string;
  expiresAtIso: string;
} {
  const secret = getAccessSecret();
  if (!secret) {
    throw new Error("Console access secret is not configured.");
  }
  const sessionJti = jti ?? crypto.randomBytes(32).toString("hex");
  const exp = Math.floor(Date.now() / 1000) + SESSION_TTL_SECONDS;
  const payload: SessionPayload = { sub: "user", jti: sessionJti, exp };
  const payloadB64 = Buffer.from(JSON.stringify(payload), "utf8").toString("base64url");
  const sig = signToken(payloadB64, secret);
  return {
    token: `${payloadB64}.${sig}`,
    jti: sessionJti,
    expiresAtIso: new Date(exp * 1000).toISOString(),
  };
}

export function verifySessionToken(token: string | undefined): boolean {
  return parseAndVerifySessionToken(token) !== null;
}

export async function getSessionHashFromCookies(): Promise<string | null> {
  const store = await cookies();
  const token = store.get(SESSION_COOKIE_NAME)?.value;
  const parsed = parseAndVerifySessionToken(token);
  if (!parsed) return null;
  return hashSessionId(parsed.jti);
}

export async function revokeServerSession(token: string | undefined): Promise<void> {
  const parsed = parseAndVerifySessionToken(token);
  if (!parsed) return;
  try {
    await aegisFetch<{ revoked: boolean }>("/api/v1/auth/logout", {
      method: "POST",
      headers: { "X-Session-Hash": hashSessionId(parsed.jti) },
      timeoutMs: 5_000,
    });
  } catch {
    // Best-effort revocation if backend is unreachable during logout
  }
}

export async function getVerifiedSession(): Promise<UserAuthSession | null> {
  const sessionHash = await getSessionHashFromCookies();
  if (!sessionHash) return null;

  try {
    return await aegisFetch<UserAuthSession>("/api/v1/auth/me", {
      method: "GET",
      headers: { "X-Session-Hash": sessionHash },
      timeoutMs: 5_000,
    });
  } catch {
    // Fail closed if session is revoked, expired, user is inactive, or backend unavailable
    return null;
  }
}

export async function isAuthenticatedSession(): Promise<boolean> {
  const session = await getVerifiedSession();
  return session !== null;
}

export async function requireOperatorSession(): Promise<UserAuthSession> {
  const session = await getVerifiedSession();
  if (!session) {
    redirect("/login");
  }
  return session;
}
