import {
  hashSessionId,
  parseAndVerifySessionToken,
  SESSION_COOKIE_NAME,
} from "@/lib/auth/token";

export class AegisApiError extends Error {
  readonly status: number;
  readonly detail: string;
  readonly retryAfter?: string;

  constructor(status: number, detail: string, retryAfter?: string) {
    super(detail);
    this.status = status;
    this.detail = detail;
    this.retryAfter = retryAfter;
  }
}

export function getBackendBaseUrl(): string {
  return (process.env.AEGIS_BACKEND_URL || "http://127.0.0.1:8000").replace(/\/+$/, "");
}

function getBackendApiKey(): string | null {
  const key = process.env.AEGIS_API_KEY?.trim();
  return key && key.length > 0 ? key : null;
}

export interface AegisFetchOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  headers?: Record<string, string>;
  requireAuth?: boolean;
  timeoutMs?: number;
}

export async function aegisFetch<T>(
  path: string,
  options: AegisFetchOptions = {},
): Promise<T> {
  const {
    method = "GET",
    body,
    headers: extraHeaders,
    requireAuth = true,
    timeoutMs = 15_000,
  } = options;
  const headers: Record<string, string> = {
    Accept: "application/json",
    ...extraHeaders,
  };

  if (requireAuth) {
    const apiKey = getBackendApiKey();
    if (!apiKey) {
      throw new AegisApiError(503, "Server API_KEY is not configured.");
    }
    headers["X-API-Key"] = apiKey;

    if (!headers["X-Session-Hash"]) {
      try {
        const { cookies } = await import("next/headers");
        const store = await cookies();
        const token = store.get(SESSION_COOKIE_NAME)?.value;
        const parsed = parseAndVerifySessionToken(token);
        if (parsed) {
          headers["X-Session-Hash"] = hashSessionId(parsed.jti);
        }
      } catch {
        // Outside Next.js request context (e.g., unit tests); no cookie available.
      }
    }
  }

  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
  }

  const url = `${getBackendBaseUrl()}${path.startsWith("/") ? path : `/${path}`}`;
  const response = await fetch(url, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
    cache: "no-store",
    signal: AbortSignal.timeout(timeoutMs),
  });

  if (response.status === 204) {
    return undefined as T;
  }

  const text = await response.text();
  let parsed: unknown = null;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = { detail: text };
    }
  }

  if (!response.ok) {
    const detail =
      parsed && typeof parsed === "object" && "detail" in parsed
        ? String((parsed as { detail: unknown }).detail)
        : `Backend request failed (${response.status}).`;
    const retryAfter = response.headers.get("Retry-After") ?? undefined;
    throw new AegisApiError(response.status, detail, retryAfter);
  }

  return parsed as T;
}

export async function aegisHealthFetch<T>(path: string): Promise<{
  ok: boolean;
  status: number;
  data: T | null;
  error: string | null;
}> {
  try {
    const url = `${getBackendBaseUrl()}${path}`;
    const response = await fetch(url, {
      method: "GET",
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal: AbortSignal.timeout(5_000),
    });
    const data = (await response.json()) as T;
    return { ok: response.ok, status: response.status, data, error: null };
  } catch (err) {
    return {
      ok: false,
      status: 0,
      data: null,
      error: err instanceof Error ? err.message : "Backend unreachable",
    };
  }
}
