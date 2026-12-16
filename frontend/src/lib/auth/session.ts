import crypto from "node:crypto";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";

export const SESSION_COOKIE_NAME = "aegis_console_session";
const SESSION_TTL_SECONDS = 60 * 60 * 12;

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

export function createSessionToken(): string {
  const secret = getAccessSecret();
  if (!secret) {
    throw new Error("Console access secret is not configured.");
  }
  const exp = Math.floor(Date.now() / 1000) + SESSION_TTL_SECONDS;
  const payload = JSON.stringify({ sub: "operator", exp });
  const payloadB64 = Buffer.from(payload, "utf8").toString("base64url");
  const sig = signToken(payloadB64, secret);
  return `${payloadB64}.${sig}`;
}

export function verifySessionToken(token: string | undefined): boolean {
  const secret = getAccessSecret();
  if (!secret || !token) return false;
  const parts = token.split(".");
  if (parts.length !== 2) return false;
  const [payloadB64, sig] = parts;
  if (!payloadB64 || !sig) return false;

  const expectedSig = signToken(payloadB64, secret);
  const sigBuf = Buffer.from(sig, "utf8");
  const expectedBuf = Buffer.from(expectedSig, "utf8");
  if (sigBuf.length !== expectedBuf.length) return false;
  if (!crypto.timingSafeEqual(sigBuf, expectedBuf)) return false;

  try {
    const parsed = JSON.parse(
      Buffer.from(payloadB64, "base64url").toString("utf8"),
    ) as { exp?: number };
    return typeof parsed.exp === "number" && parsed.exp > Math.floor(Date.now() / 1000);
  } catch {
    return false;
  }
}

export async function isAuthenticatedSession(): Promise<boolean> {
  const store = await cookies();
  const token = store.get(SESSION_COOKIE_NAME)?.value;
  return verifySessionToken(token);
}

export async function requireOperatorSession(): Promise<void> {
  const ok = await isAuthenticatedSession();
  if (!ok) {
    redirect("/login");
  }
}
