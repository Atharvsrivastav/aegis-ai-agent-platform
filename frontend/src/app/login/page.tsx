"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { ShieldCheck } from "lucide-react";

export default function LoginPage() {
  const router = useRouter();
  const [passphrase, setPassphrase] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const res = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ passphrase }),
      });
      if (!res.ok) {
        const data = (await res.json().catch(() => ({}))) as { detail?: string };
        setError(data.detail ?? "Authentication failed.");
        return;
      }
      router.push("/overview");
      router.refresh();
    } catch {
      setError("Unable to reach console authentication service.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-[#09090b] px-4">
      <div className="w-full max-w-sm rounded-lg border border-zinc-800 bg-[#111114] p-6">
        <div className="flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded border border-indigo-500/40 bg-indigo-500/15 text-indigo-300">
            <ShieldCheck className="h-4 w-4" />
          </div>
          <div>
            <h1 className="text-sm font-semibold text-zinc-100">AEGIS Console</h1>
            <p className="text-xs text-zinc-400">Operator Access Gate</p>
          </div>
        </div>

        <p className="mt-4 text-xs text-zinc-400">
          Enter the server-configured operator access passphrase to establish an
          HttpOnly console session.
        </p>

        <form onSubmit={onSubmit} className="mt-4 space-y-3">
          <div>
            <label
              htmlFor="passphrase"
              className="block text-xs font-medium text-zinc-300"
            >
              Operator Passphrase
            </label>
            <input
              id="passphrase"
              name="passphrase"
              type="password"
              required
              autoComplete="current-password"
              value={passphrase}
              onChange={(e) => setPassphrase(e.target.value)}
              className="mt-1.5 w-full rounded-md border border-zinc-800 bg-[#09090b] px-3 py-2 text-sm text-zinc-100 placeholder:text-zinc-600 focus:border-indigo-500 focus:outline-none"
              placeholder="••••••••••••"
            />
          </div>

          {error ? (
            <p role="alert" className="text-xs text-rose-400">
              {error}
            </p>
          ) : null}

          <button
            type="submit"
            disabled={loading}
            className="w-full rounded-md bg-indigo-600 px-3 py-2 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            {loading ? "Signing in..." : "Sign in to Console"}
          </button>
        </form>
      </div>
    </div>
  );
}
