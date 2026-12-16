import crypto from "node:crypto";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { aegisFetch } from "@/lib/api/client";

export const SESSION_COOKIE_NAME = "aegis_console_session";
export const SESSION_TTL_SECONDS = 60 * 60 * 12;

interface SessionPayload {
  sub: "operator";
  jti: string;
  exp: number;
}

function getAccessSecret(): string | null {
  const configured =
    process.env.AEGIS_CONSOLE_ACCESS_SECRET || process.env.AEGIS_API_KEY || "";
  return configured.trim().length > 0 ? configured.trim() : null;
}

export function isConsoleAuthConfigured(): boolean {
  return getAccessSecret() !== null;
}

export function verifyOperatorPassphrase(candidate: string): boolean {
  const secret = getAccessSecret();
  if (!secret || !candidate) return false;
  const a = Buffer.from(candidate, "utf8");
  const b = Buffer.from(secret, "utf8");
  if (a.length !== b.length) return false;
  return crypto.timingSafeEqual(a, b);
}

function signToken(payloadB64: string, secret: string): string {
  return crypto.createHmac("sha256", secret).update(payloadB64).digest("base64url");
}

export function hashSessionId(jti: string): string {
  return crypto.createHash("sha256").update(jti, "utf8").digest("hex");
}

export function hashClientIp(rawIp: string): string {
  const secret = getAccessSecret() ?? "aegis-fallback-salt";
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
  const payload: SessionPayload = { sub: "operator", jti: sessionJti, exp };
  const payloadB64 = Buffer.from(JSON.stringify(payload), "utf8").toString("base64url");
  const sig = signToken(payloadB64, secret);
  return {
    token: `${payloadB64}.${sig}`,
    jti: sessionJti,
    expiresAtIso: new Date(exp * 1000).toISOString(),
  };
}

export function parseAndVerifySessionToken(token: string | undefined): SessionPayload | null {
  const secret = getAccessSecret();
  if (!secret || !token) return null;
  const parts = token.split(".");
  if (parts.length !== 2) return null;
  const [payloadB64, sig] = parts;
  if (!payloadB64 || !sig) return null;

  const expectedSig = signToken(payloadB64, secret);
  const sigBuf = Buffer.from(sig, "utf8");
  const expectedBuf = Buffer.from(expectedSig, "utf8");
  if (sigBuf.length !== expectedBuf.length) return null;
  if (!crypto.timingSafeEqual(sigBuf, expectedBuf)) return null;

  try {
    const parsed = JSON.parse(
      Buffer.from(payloadB64, "base64url").toString("utf8"),
    ) as Partial<SessionPayload>;
    if (
      parsed.sub !== "operator" ||
      typeof parsed.jti !== "string" ||
      parsed.jti.length < 32 ||
      typeof parsed.exp !== "number" ||
      parsed.exp <= Math.floor(Date.now() / 1000)
    ) {
      return null;
    }
    return { sub: "operator", jti: parsed.jti, exp: parsed.exp };
  } catch {
    return null;
  }
}

export function verifySessionToken(token: string | undefined): boolean {
  return parseAndVerifySessionToken(token) !== null;
}

export async function persistServerSession(
  jti: string,
  expiresAtIso: string,
): Promise<void> {
  await aegisFetch<{ active: boolean }>("/api/v1/console-auth/sessions", {
    method: "POST",
    body: {
      session_id_hash: hashSessionId(jti),
      expires_at: expiresAtIso,
    },
    timeoutMs: 5_000,
  });
}

export async function revokeServerSession(token: string | undefined): Promise<void> {
  const parsed = parseAndVerifySessionToken(token);
  if (!parsed) return;
  try {
    await aegisFetch<{ active: boolean }>("/api/v1/console-auth/sessions/revoke", {
      method: "POST",
      body: { session_id_hash: hashSessionId(parsed.jti) },
      timeoutMs: 5_000,
    });
  } catch {
    // Best-effort revocation if backend is unreachable during logout
  }
}

export async function isAuthenticatedSession(): Promise<boolean> {
  const store = await cookies();
  const token = store.get(SESSION_COOKIE_NAME)?.value;
  const parsed = parseAndVerifySessionToken(token);
  if (!parsed) return false;

  try {
    const res = await aegisFetch<{ active: boolean }>(
      "/api/v1/console-auth/sessions/verify",
      {
        method: "POST",
        body: { session_id_hash: hashSessionId(parsed.jti) },
        timeoutMs: 5_000,
      },
    );
    return res.active === true;
  } catch {
    // Fail closed if backend revocation state cannot be verified
    return false;
  }
}

export async function requireOperatorSession(): Promise<void> {
  const ok = await isAuthenticatedSession();
  if (!ok) {
    redirect("/login");
  }
}
