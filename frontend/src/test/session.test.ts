import { afterEach, describe, expect, it } from "vitest";
import {
  createSessionToken,
  hashClientIp,
  hashSessionId,
  isConsoleAuthConfigured,
  parseAndVerifySessionToken,
  verifyOperatorPassphrase,
  verifySessionToken,
} from "@/lib/auth/session";

describe("operator console session gate", () => {
  const origSecret = process.env.AEGIS_CONSOLE_ACCESS_SECRET;
  const origKey = process.env.AEGIS_API_KEY;

  afterEach(() => {
    process.env.AEGIS_CONSOLE_ACCESS_SECRET = origSecret;
    process.env.AEGIS_API_KEY = origKey;
  });

  it("fails closed when no access secret is configured", () => {
    delete process.env.AEGIS_CONSOLE_ACCESS_SECRET;
    delete process.env.AEGIS_API_KEY;
    expect(isConsoleAuthConfigured()).toBe(false);
    expect(verifyOperatorPassphrase("anything")).toBe(false);
    expect(verifySessionToken("invalid.token")).toBe(false);
  });

  it("creates and verifies HMAC-signed session tokens with jti and rejects tampering", () => {
    process.env.AEGIS_CONSOLE_ACCESS_SECRET = "super-secret-operator-passphrase";
    expect(isConsoleAuthConfigured()).toBe(true);
    expect(verifyOperatorPassphrase("super-secret-operator-passphrase")).toBe(true);
    expect(verifyOperatorPassphrase("wrong")).toBe(false);

    const { token, jti } = createSessionToken();
    const parsed = parseAndVerifySessionToken(token);
    expect(parsed).not.toBeNull();
    expect(parsed?.jti).toBe(jti);
    expect(hashSessionId(jti)).toHaveLength(64);
    expect(hashClientIp("127.0.0.1")).toHaveLength(64);

    expect(verifySessionToken(`${token}tampered`)).toBe(false);
    expect(verifySessionToken("not-a-jwt")).toBe(false);
  });
});
