"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useState } from "react";
import {
  Activity,
  Bell,
  Bot,
  Building2,
  Coins,
  FlaskConical,
  GitBranch,
  LayoutDashboard,
  LogOut,
  Menu,
  PanelLeftClose,
  PanelLeftOpen,
  Settings,
  Shield,
  Workflow,
  X,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { StatusBadge } from "@/components/ui/status-badge";
import { AEGIS_PERMISSIONS, hasPermission } from "@/lib/auth/permissions";
import type { UserAuthSession } from "@/lib/auth/session";

const PRIMARY_NAV = [
  {
    href: "/overview",
    label: "Overview",
    icon: LayoutDashboard,
    permission: AEGIS_PERMISSIONS.OBSERVABILITY_READ,
  },
  {
    href: "/agents",
    label: "Agents",
    icon: Bot,
    permission: AEGIS_PERMISSIONS.AGENTS_READ,
  },
  {
    href: "/executions",
    label: "Executions",
    icon: Activity,
    permission: AEGIS_PERMISSIONS.OBSERVABILITY_READ,
  },
  {
    href: "/traces",
    label: "Traces",
    icon: GitBranch,
    permission: AEGIS_PERMISSIONS.OBSERVABILITY_READ,
  },
  {
    href: "/evaluations",
    label: "Evaluations",
    icon: FlaskConical,
    permission: AEGIS_PERMISSIONS.EVALUATIONS_READ,
  },
  {
    href: "/tools",
    label: "Tool Security",
    icon: Shield,
    permission: AEGIS_PERMISSIONS.TOOLS_READ,
  },
  {
    href: "/jobs",
    label: "Jobs & Workers",
    icon: Workflow,
    permission: AEGIS_PERMISSIONS.JOBS_READ,
  },
  {
    href: "/costs",
    label: "Cost Intelligence",
    icon: Coins,
    permission: AEGIS_PERMISSIONS.COSTS_READ,
  },
  {
    href: "/alerts",
    label: "Alerts",
    icon: Bell,
    permission: AEGIS_PERMISSIONS.ALERTS_READ,
  },
] as const;

export function ConsoleShell({
  children,
  backendStatus,
  environment,
  session,
}: {
  children: React.ReactNode;
  backendStatus: "ok" | "unavailable";
  environment: string;
  session: UserAuthSession;
}) {
  const pathname = usePathname();
  const router = useRouter();
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [switchingOrg, setSwitchingOrg] = useState(false);
  const [switchError, setSwitchError] = useState<string | null>(null);

  const segments = pathname.split("/").filter(Boolean);
  const visibleNav = PRIMARY_NAV.filter((item) =>
    hasPermission(session.permissions, item.permission),
  );

  async function handleOrganizationChange(organizationId: string) {
    if (!organizationId || organizationId === session.active_organization_id) return;
    setSwitchingOrg(true);
    setSwitchError(null);
    try {
      const res = await fetch("/api/auth/switch-organization", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ organization_id: organizationId }),
      });
      if (res.status === 401) {
        router.push("/login");
        router.refresh();
        return;
      }
      if (!res.ok) {
        const errBody = (await res.json().catch(() => ({}))) as { detail?: string };
        setSwitchError(errBody.detail ?? "Unable to switch organization.");
        return;
      }
      // Full navigation reload guarantees zero stale client state from the previous org
      window.location.assign(pathname);
    } finally {
      setSwitchingOrg(false);
    }
  }

  async function handleLogout() {
    await fetch("/api/auth/logout", { method: "POST" });
    router.push("/login");
    router.refresh();
  }

  const navContent = (
    <div className="flex h-full flex-col justify-between">
      <div>
        <div className="flex h-13 items-center justify-between border-b border-zinc-800/80 px-3">
          <Link href="/overview" className="flex items-center gap-2.5 overflow-hidden">
            <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded border border-indigo-500/40 bg-indigo-500/15 font-mono text-xs font-bold text-indigo-300">
              AE
            </div>
            {!collapsed ? (
              <div className="min-w-0">
                <p className="truncate text-sm font-semibold tracking-tight text-zinc-100">
                  AEGIS
                </p>
                <p className="truncate text-[10px] text-zinc-400">Agent Reliability</p>
              </div>
            ) : null}
          </Link>
          <button
            type="button"
            onClick={() => setCollapsed((v) => !v)}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            className="hidden rounded p-1 text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100 lg:inline-flex"
          >
            {collapsed ? (
              <PanelLeftOpen className="h-4 w-4" />
            ) : (
              <PanelLeftClose className="h-4 w-4" />
            )}
          </button>
          <button
            type="button"
            onClick={() => setMobileOpen(false)}
            aria-label="Close navigation"
            className="rounded p-1 text-zinc-400 hover:bg-zinc-800 lg:hidden"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <nav aria-label="Primary navigation" className="space-y-0.5 p-2">
          {visibleNav.map((item) => {
            const active =
              pathname === item.href || pathname.startsWith(`${item.href}/`);
            const Icon = item.icon;
            return (
              <Link
                key={item.href}
                href={item.href}
                onClick={() => setMobileOpen(false)}
                className={cn(
                  "flex items-center gap-2.5 rounded-md px-2.5 py-2 text-xs font-medium transition-colors",
                  active
                    ? "bg-zinc-800/90 text-zinc-100"
                    : "text-zinc-400 hover:bg-zinc-900 hover:text-zinc-200",
                )}
              >
                <Icon className="h-4 w-4 shrink-0" />
                {!collapsed ? <span className="truncate">{item.label}</span> : null}
              </Link>
            );
          })}
        </nav>
      </div>

      <div className="space-y-2 border-t border-zinc-800/80 p-2">
        <Link
          href="/organization"
          onClick={() => setMobileOpen(false)}
          className={cn(
            "flex items-center gap-2.5 rounded-md px-2.5 py-2 text-xs font-medium transition-colors",
            pathname === "/organization" || pathname.startsWith("/organization/")
              ? "bg-zinc-800/90 text-zinc-100"
              : "text-zinc-400 hover:bg-zinc-900 hover:text-zinc-200",
          )}
        >
          <Building2 className="h-4 w-4 shrink-0" />
          {!collapsed ? <span>Organization</span> : null}
        </Link>

        <Link
          href="/settings"
          onClick={() => setMobileOpen(false)}
          className={cn(
            "flex items-center gap-2.5 rounded-md px-2.5 py-2 text-xs font-medium transition-colors",
            pathname === "/settings"
              ? "bg-zinc-800/90 text-zinc-100"
              : "text-zinc-400 hover:bg-zinc-900 hover:text-zinc-200",
          )}
        >
          <Settings className="h-4 w-4 shrink-0" />
          {!collapsed ? <span>Settings</span> : null}
        </Link>

        {!collapsed ? (
          <div className="space-y-2 rounded-md border border-zinc-800/80 bg-[#09090b] p-2.5 text-[11px]">
            <div>
              <p className="truncate font-medium text-zinc-200">{session.user.full_name}</p>
              <p className="truncate text-[10px] text-zinc-400">{session.user.email}</p>
            </div>
            <div>
              <label
                htmlFor="org-switcher"
                className="block text-[10px] font-medium text-zinc-400"
              >
                Organization
              </label>
              <select
                id="org-switcher"
                aria-label="Active organization"
                disabled={switchingOrg || session.organizations.length === 0}
                value={session.active_organization_id ?? ""}
                onChange={(e) => handleOrganizationChange(e.target.value)}
                className="mt-1 w-full rounded border border-zinc-800 bg-[#111114] px-2 py-1 text-[11px] text-zinc-200 focus:border-indigo-500 focus:outline-none disabled:opacity-60"
              >
                {session.organizations.map((org) => (
                  <option key={org.id} value={org.id}>
                    {org.name} ({org.role})
                  </option>
                ))}
              </select>
              {switchError ? (
                <p role="alert" className="mt-1 text-[10px] text-red-400">
                  {switchError}
                </p>
              ) : null}
            </div>
            <div className="flex items-center justify-between">
              <span className="text-zinc-400">Backend API</span>
              <StatusBadge status={backendStatus} />
            </div>
            <div className="flex items-center justify-between">
              <span className="text-zinc-400">Env</span>
              <span className="font-mono text-zinc-300">{environment}</span>
            </div>
          </div>
        ) : null}

        <button
          type="button"
          onClick={handleLogout}
          className="flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-xs font-medium text-zinc-400 hover:bg-zinc-900 hover:text-zinc-200"
        >
          <LogOut className="h-4 w-4 shrink-0" />
          {!collapsed ? <span>Sign out</span> : null}
        </button>
      </div>
    </div>
  );

  return (
    <div className="flex min-h-screen bg-[#09090b] text-zinc-100">
      {/* Desktop sidebar */}
      <aside
        className={cn(
          "hidden shrink-0 border-r border-zinc-800/80 bg-[#111114] transition-all lg:block",
          collapsed ? "w-14" : "w-56",
        )}
      >
        <div className="sticky top-0 h-screen">{navContent}</div>
      </aside>

      {/* Mobile drawer */}
      {mobileOpen ? (
        <div className="fixed inset-0 z-40 flex lg:hidden">
          <div
            className="fixed inset-0 bg-black/70"
            onClick={() => setMobileOpen(false)}
          />
          <aside className="relative z-50 h-full w-60 border-r border-zinc-800 bg-[#111114]">
            {navContent}
          </aside>
        </div>
      ) : null}

      {/* Main area */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex h-13 items-center justify-between border-b border-zinc-800/80 bg-[#09090b]/95 px-4 backdrop-blur-sm sm:px-6">
          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={() => setMobileOpen(true)}
              aria-label="Open navigation"
              className="rounded p-1.5 text-zinc-400 hover:bg-zinc-900 hover:text-zinc-100 lg:hidden"
            >
              <Menu className="h-4 w-4" />
            </button>
            <nav aria-label="Breadcrumb" className="flex items-center gap-1.5 text-xs">
              <Link href="/overview" className="text-zinc-400 hover:text-zinc-300">
                AEGIS
              </Link>
              {segments.map((seg, idx) => {
                const href = `/${segments.slice(0, idx + 1).join("/")}`;
                const isLast = idx === segments.length - 1;
                return (
                  <span key={href} className="flex items-center gap-1.5">
                    <span className="text-zinc-700">/</span>
                    {isLast ? (
                      <span className="font-mono text-zinc-200">{seg}</span>
                    ) : (
                      <Link href={href} className="text-zinc-400 hover:text-zinc-200">
                        {seg}
                      </Link>
                    )}
                  </span>
                );
              })}
            </nav>
          </div>
          <div className="flex items-center gap-2">
            <span className="hidden rounded border border-zinc-800 bg-[#111114] px-2 py-0.5 font-mono text-[11px] text-zinc-400 sm:inline-block">
              env:{environment}
            </span>
            <StatusBadge status={backendStatus} />
          </div>
        </header>

        <main
          key={session.active_organization_id ?? "no-org"}
          className="mx-auto w-full max-w-7xl flex-1 px-4 py-6 sm:px-6"
        >
          {children}
        </main>
      </div>
    </div>
  );
}
