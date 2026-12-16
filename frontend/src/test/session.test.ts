import { afterEach, describe, expect, it } from "vitest";
import {
  createSessionToken,
  isConsoleAuthConfigured,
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

  it("creates and verifies HMAC-signed session tokens and rejects tampering", () => {
    process.env.AEGIS_CONSOLE_ACCESS_SECRET = "super-secret-operator-passphrase";
    expect(isConsoleAuthConfigured()).toBe(true);
    expect(verifyOperatorPassphrase("super-secret-operator-passphrase")).toBe(true);
    expect(verifyOperatorPassphrase("wrong")).toBe(false);

    const token = createSessionToken();
    expect(verifySessionToken(token)).toBe(true);
    expect(verifySessionToken(`${token}tampered`)).toBe(false);
  });
});
