const STATE_CHANGING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export function isTrustedProxyEnabled(): boolean {
  return process.env.AEGIS_TRUSTED_PROXY?.toLowerCase() === "true";
}

export function resolveRequestHost(request: Request): string | null {
  const hostHeader = isTrustedProxyEnabled()
    ? request.headers.get("x-forwarded-host") || request.headers.get("host")
    : request.headers.get("host");
  if (!hostHeader) return null;
  const cleanHost = hostHeader.split(",")[0]?.trim().toLowerCase() ?? "";
  if (!cleanHost || /[\s/\\@]/.test(cleanHost)) return null;
  return cleanHost;
}

export function resolveClientIp(request: Request): string {
  if (isTrustedProxyEnabled()) {
    const forwarded = request.headers.get("x-forwarded-for");
    if (forwarded) {
      const first = forwarded.split(",")[0]?.trim();
      if (first) return first;
    }
    const realIp = request.headers.get("x-real-ip")?.trim();
    if (realIp) return realIp;
  }
  return "direct-local-client";
}

export function validateCsrfRequest(request: Request): {
  ok: boolean;
  reason?: string;
} {
  const host = resolveRequestHost(request);
  if (!host) {
    return { ok: false, reason: "Missing or untrusted Host header." };
  }

  const allowedHostsRaw = process.env.AEGIS_ALLOWED_HOSTS?.trim();
  if (allowedHostsRaw) {
    const allowedHosts = allowedHostsRaw
      .split(",")
      .map((h) => h.trim().toLowerCase())
      .filter(Boolean);
    if (!allowedHosts.includes(host)) {
      return { ok: false, reason: "Untrusted Host header." };
    }
  }

  if (!STATE_CHANGING_METHODS.has(request.method.toUpperCase())) {
    return { ok: true };
  }

  const origin = request.headers.get("origin")?.trim();
  if (!origin) {
    return { ok: false, reason: "Missing Origin header on state-changing request." };
  }

  let originHost: string;
  try {
    originHost = new URL(origin).host.toLowerCase();
  } catch {
    return { ok: false, reason: "Malformed Origin header." };
  }

  const allowedOriginsRaw = process.env.AEGIS_APP_ORIGIN?.trim();
  if (allowedOriginsRaw) {
    const allowedOrigins = allowedOriginsRaw
      .split(",")
      .map((o) => o.trim().toLowerCase().replace(/\/+$/, ""))
      .filter(Boolean);
    if (!allowedOrigins.includes(origin.toLowerCase().replace(/\/+$/, ""))) {
      return { ok: false, reason: "Cross-origin request rejected." };
    }
    return { ok: true };
  }

  if (originHost !== host) {
    return { ok: false, reason: "Origin does not match Host." };
  }
  return { ok: true };
}
