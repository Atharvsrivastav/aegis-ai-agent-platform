import { ConsoleShell } from "@/components/layout/console-shell";
import { getApiHealth } from "@/lib/api/health.api";
import { requireOperatorSession } from "@/lib/auth/session";

export const dynamic = "force-dynamic";

export default async function ConsoleLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const session = await requireOperatorSession();
  const health = await getApiHealth();
  const backendStatus = health.ok ? "ok" : "unavailable";
  const environment =
    health.data?.environment || process.env.AEGIS_ENVIRONMENT || "unknown";

  return (
    <ConsoleShell
      backendStatus={backendStatus}
      environment={environment}
      session={session}
    >
      {children}
    </ConsoleShell>
  );
}
