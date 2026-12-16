import crypto from "node:crypto";

export const SESSION_COOKIE_NAME = "aegis_console_session";
export const SESSION_TTL_SECONDS = 60 * 60 * 12;

export interface SessionPayload {
  sub: "operator" | "user";
  jti: string;
  exp: number;
}

export function getAccessSecret(): string | null {
  const configured =
    process.env.AEGIS_CONSOLE_ACCESS_SECRET || process.env.AEGIS_API_KEY || "";
  return configured.trim().length > 0 ? configured.trim() : null;
}

export function signToken(payloadB64: string, secret: string): string {
  return crypto.createHmac("sha256", secret).update(payloadB64).digest("base64url");
}

export function hashSessionId(jti: string): string {
  return crypto.createHash("sha256").update(jti, "utf8").digest("hex");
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
      (parsed.sub !== "user" && parsed.sub !== "operator") ||
      typeof parsed.jti !== "string" ||
      parsed.jti.length < 32 ||
      typeof parsed.exp !== "number" ||
      parsed.exp <= Math.floor(Date.now() / 1000)
    ) {
      return null;
    }
    return { sub: parsed.sub, jti: parsed.jti, exp: parsed.exp };
  } catch {
    return null;
  }
}
