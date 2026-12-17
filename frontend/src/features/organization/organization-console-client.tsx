"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { Building2, ShieldCheck, Trash2, UserPlus } from "lucide-react";
import { ConfirmDialog } from "@/components/feedback/confirm-dialog";
import { StatusBadge } from "@/components/ui/status-badge";
import { SecurityAuditPanel } from "@/features/organization/security-audit-panel";
import { AEGIS_PERMISSIONS, hasPermission } from "@/lib/auth/permissions";
import type {
  OrganizationDetail,
  OrganizationMember,
  OrganizationRole,
} from "@/types/aegis";

const ROLE_OPTIONS: readonly OrganizationRole[] = [
  "owner",
  "admin",
  "developer",
  "viewer",
];

function formatDate(iso: string): string {
  try {
    return new Date(iso).toLocaleDateString("en-US", {
      year: "numeric",
      month: "short",
      day: "numeric",
    });
  } catch {
    return iso;
  }
}

export function OrganizationConsoleClient({
  organization,
  initialMembers,
  permissions,
  currentUserId,
}: {
  organization: OrganizationDetail;
  initialMembers: OrganizationMember[];
  permissions: readonly string[];
  currentUserId: string;
}) {
  const router = useRouter();
  const canManageMembers = hasPermission(
    permissions,
    AEGIS_PERMISSIONS.MEMBERS_MANAGE,
  );
  const isOrgAdmin = hasPermission(permissions, AEGIS_PERMISSIONS.ORG_ADMIN);

  const [orgState, setOrgState] = useState<OrganizationDetail>(organization);
  const [members, setMembers] = useState<OrganizationMember[]>(initialMembers);
  const [orgNameInput, setOrgNameInput] = useState(organization.name);
  const [savingOrgName, setSavingOrgName] = useState(false);

  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteRole, setInviteRole] = useState<OrganizationRole>("developer");
  const [addingMember, setAddingMember] = useState(false);

  const [pendingRoleChange, setPendingRoleChange] = useState<{
    member: OrganizationMember;
    nextRole: OrganizationRole;
  } | null>(null);
  const [pendingRemove, setPendingRemove] =
    useState<OrganizationMember | null>(null);
  const [mutatingMemberId, setMutatingMemberId] = useState<string | null>(null);

  const [feedback, setFeedback] = useState<{
    type: "success" | "error";
    message: string;
  } | null>(null);

  const assignableRoles = isOrgAdmin
    ? ROLE_OPTIONS
    : ROLE_OPTIONS.filter((r) => r !== "owner");

  function handleUnauthorized(status: number): boolean {
    if (status === 401) {
      router.push("/login");
      router.refresh();
      return true;
    }
    return false;
  }

  async function refreshMembers() {
    const [orgRes, memRes] = await Promise.all([
      fetch("/api/console/organization"),
      fetch("/api/console/organization/members"),
    ]);
    if (handleUnauthorized(orgRes.status) || handleUnauthorized(memRes.status)) {
      return;
    }
    if (orgRes.ok) {
      const updatedOrg = (await orgRes.json()) as OrganizationDetail;
      setOrgState(updatedOrg);
      setOrgNameInput(updatedOrg.name);
    }
    if (memRes.ok) {
      const memData = (await memRes.json()) as { items: OrganizationMember[] };
      setMembers(memData.items);
    }
    router.refresh();
  }

  async function handleRenameOrganization(e: React.FormEvent) {
    e.preventDefault();
    if (!isOrgAdmin) return;
    setSavingOrgName(true);
    setFeedback(null);
    try {
      const res = await fetch("/api/console/organization", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: orgNameInput.trim() }),
      });
      if (handleUnauthorized(res.status)) return;
      const body = (await res.json().catch(() => ({}))) as {
        detail?: string;
      } & Partial<OrganizationDetail>;
      if (!res.ok) {
        setFeedback({
          type: "error",
          message: body.detail ?? "Unable to update organization name.",
        });
        return;
      }
      setOrgState(body as OrganizationDetail);
      setFeedback({
        type: "success",
        message: "Organization name updated.",
      });
      router.refresh();
    } finally {
      setSavingOrgName(false);
    }
  }

  async function handleAddMember(e: React.FormEvent) {
    e.preventDefault();
    if (!canManageMembers) return;
    setAddingMember(true);
    setFeedback(null);
    try {
      const res = await fetch("/api/console/organization/members", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: inviteEmail.trim(),
          role: inviteRole,
        }),
      });
      if (handleUnauthorized(res.status)) return;
      const body = (await res.json().catch(() => ({}))) as {
        detail?: string;
      };
      if (!res.ok) {
        setFeedback({
          type: "error",
          message: body.detail ?? "Failed to add member.",
        });
        return;
      }
      setInviteEmail("");
      setFeedback({
        type: "success",
        message: `Added member with ${inviteRole} role.`,
      });
      await refreshMembers();
    } finally {
      setAddingMember(false);
    }
  }

  async function confirmRoleChange() {
    if (!pendingRoleChange) return;
    const { member, nextRole } = pendingRoleChange;
    setMutatingMemberId(member.id);
    setFeedback(null);
    try {
      const res = await fetch(
        `/api/console/organization/members/${member.id}`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ role: nextRole }),
        },
      );
      if (handleUnauthorized(res.status)) return;
      const body = (await res.json().catch(() => ({}))) as {
        detail?: string;
      };
      if (!res.ok) {
        setFeedback({
          type: "error",
          message: body.detail ?? "Failed to update member role.",
        });
        return;
      }
      setFeedback({
        type: "success",
        message: `Updated ${member.full_name}'s role to ${nextRole}.`,
      });
      await refreshMembers();
    } finally {
      setMutatingMemberId(null);
      setPendingRoleChange(null);
    }
  }

  async function confirmRemoveMember() {
    if (!pendingRemove) return;
    const member = pendingRemove;
    setMutatingMemberId(member.id);
    setFeedback(null);
    try {
      const res = await fetch(
        `/api/console/organization/members/${member.id}`,
        {
          method: "DELETE",
        },
      );
      if (handleUnauthorized(res.status)) return;
      if (!res.ok) {
        const body = (await res.json().catch(() => ({}))) as {
          detail?: string;
        };
        setFeedback({
          type: "error",
          message: body.detail ?? "Failed to remove member.",
        });
        return;
      }
      setFeedback({
        type: "success",
        message: `Removed ${member.full_name} from ${orgState.name}.`,
      });
      await refreshMembers();
    } finally {
      setMutatingMemberId(null);
      setPendingRemove(null);
    }
  }

  return (
    <div className="space-y-6">
      {feedback ? (
        <div
          role="status"
          className={
            feedback.type === "error"
              ? "rounded-md border border-red-500/40 bg-red-500/10 px-4 py-2.5 text-xs text-red-200"
              : "rounded-md border border-emerald-500/40 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-200"
          }
        >
          {feedback.message}
        </div>
      ) : null}

      {/* Organization Overview */}
      <section className="rounded-lg border border-zinc-800/90 bg-[#111114] p-5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-md border border-indigo-500/30 bg-indigo-500/10 text-indigo-300">
              <Building2 className="h-4 w-4" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-semibold text-zinc-100">
                  {orgState.name}
                </h2>
                <StatusBadge status={orgState.status} />
                <span className="rounded border border-indigo-500/30 bg-indigo-500/10 px-1.5 py-0.5 font-mono text-[10px] text-indigo-300">
                  active workspace
                </span>
              </div>
              <p className="mt-0.5 font-mono text-[11px] text-zinc-400">
                slug: {orgState.slug} · id: {orgState.id}
              </p>
            </div>
          </div>

          <div className="grid grid-cols-3 gap-4 text-xs">
            <div>
              <p className="text-zinc-400">Your Role</p>
              <p className="mt-0.5 font-mono font-medium text-indigo-300">
                {orgState.current_user_role}
              </p>
            </div>
            <div>
              <p className="text-zinc-400">Membership</p>
              <p className="mt-0.5 font-mono text-zinc-200">
                {orgState.current_membership_status}
              </p>
            </div>
            <div>
              <p className="text-zinc-400">Members</p>
              <p className="mt-0.5 font-mono text-zinc-200">
                {orgState.member_count}
              </p>
            </div>
          </div>
        </div>

        {/* Owner-only Organization Settings */}
        <div className="mt-5 border-t border-zinc-800/80 pt-4">
          <h3 className="text-xs font-medium text-zinc-200">
            Organization Settings
          </h3>
          {isOrgAdmin ? (
            <form
              onSubmit={handleRenameOrganization}
              className="mt-2.5 flex flex-wrap items-end gap-3"
            >
              <div className="min-w-[240px] flex-1 max-w-sm">
                <label
                  htmlFor="org-name-input"
                  className="block text-[11px] text-zinc-400"
                >
                  Organization Display Name
                </label>
                <input
                  id="org-name-input"
                  type="text"
                  required
                  minLength={2}
                  maxLength={120}
                  value={orgNameInput}
                  onChange={(e) => setOrgNameInput(e.target.value)}
                  className="mt-1 w-full rounded-md border border-zinc-800 bg-[#09090b] px-3 py-1.5 text-xs text-zinc-100 focus:border-indigo-500 focus:outline-none"
                />
              </div>
              <button
                type="submit"
                disabled={savingOrgName || orgNameInput.trim() === orgState.name}
                className="rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
              >
                {savingOrgName ? "Saving..." : "Save Name"}
              </button>
            </form>
          ) : (
            <p className="mt-1.5 text-xs text-zinc-400">
              Only organization Owners (<span className="font-mono">org:admin</span>)
              can modify organization settings.
            </p>
          )}
        </div>
      </section>

      {/* Effective Permissions Summary */}
      <section className="rounded-lg border border-zinc-800/90 bg-[#111114] p-4">
        <div className="flex items-center gap-2">
          <ShieldCheck className="h-4 w-4 text-indigo-400" />
          <h3 className="text-xs font-medium text-zinc-200">
            Effective Permissions ({orgState.current_user_role})
          </h3>
        </div>
        <div className="mt-2.5 flex flex-wrap gap-1.5">
          {permissions.map((perm) => (
            <span
              key={perm}
              className="rounded border border-zinc-800 bg-[#09090b] px-2 py-0.5 font-mono text-[10px] text-zinc-300"
            >
              {perm}
            </span>
          ))}
        </div>
      </section>

      {/* Add Member (Authorized Only) */}
      {canManageMembers ? (
        <section className="rounded-lg border border-zinc-800/90 bg-[#111114] p-5">
          <div className="flex items-center gap-2">
            <UserPlus className="h-4 w-4 text-indigo-400" />
            <h3 className="text-sm font-medium text-zinc-200">
              Add Existing User to Organization
            </h3>
          </div>
          <p className="mt-1 text-xs text-zinc-400">
            Add an already-registered AEGIS user by exact email address. Email
            invitation delivery is not configured in this environment.
          </p>
          <form
            onSubmit={handleAddMember}
            className="mt-3 flex flex-wrap items-end gap-3"
          >
            <div className="min-w-[240px] flex-1">
              <label
                htmlFor="member-email-input"
                className="block text-[11px] text-zinc-400"
              >
                Registered User Email
              </label>
              <input
                id="member-email-input"
                type="email"
                required
                placeholder="colleague@company.com"
                value={inviteEmail}
                onChange={(e) => setInviteEmail(e.target.value)}
                className="mt-1 w-full rounded-md border border-zinc-800 bg-[#09090b] px-3 py-1.5 text-xs text-zinc-100 focus:border-indigo-500 focus:outline-none"
              />
            </div>
            <div className="w-40">
              <label
                htmlFor="member-role-select"
                className="block text-[11px] text-zinc-400"
              >
                Role
              </label>
              <select
                id="member-role-select"
                value={inviteRole}
                onChange={(e) =>
                  setInviteRole(e.target.value as OrganizationRole)
                }
                className="mt-1 w-full rounded-md border border-zinc-800 bg-[#09090b] px-2.5 py-1.5 text-xs text-zinc-100 focus:border-indigo-500 focus:outline-none"
              >
                {assignableRoles.map((r) => (
                  <option key={r} value={r}>
                    {r}
                  </option>
                ))}
              </select>
            </div>
            <button
              type="submit"
              disabled={addingMember}
              className="rounded-md bg-indigo-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              {addingMember ? "Adding..." : "Add Member"}
            </button>
          </form>
        </section>
      ) : null}

      {/* Members Table */}
      <section className="rounded-lg border border-zinc-800/90 bg-[#111114]">
        <div className="border-b border-zinc-800/80 px-5 py-3.5">
          <h3 className="text-sm font-medium text-zinc-200">
            Organization Members ({members.length})
          </h3>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800/80 bg-[#09090b]/60 text-[11px] text-zinc-400">
              <tr>
                <th className="px-4 py-2.5 font-medium">Member</th>
                <th className="px-4 py-2.5 font-medium">Email</th>
                <th className="px-4 py-2.5 font-medium">Role</th>
                <th className="px-4 py-2.5 font-medium">Status</th>
                <th className="px-4 py-2.5 font-medium">Joined</th>
                {canManageMembers ? (
                  <th className="px-4 py-2.5 text-right font-medium">
                    Actions
                  </th>
                ) : null}
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/70">
              {members.map((m) => {
                const isSelf = m.user_id === currentUserId;
                const lockedOwnerForAdmin =
                  m.role === "owner" && !isOrgAdmin;
                const canEditRow = canManageMembers && !lockedOwnerForAdmin;
                return (
                  <tr key={m.id} className="hover:bg-zinc-900/40">
                    <td className="px-4 py-3 font-medium text-zinc-200">
                      {m.full_name}
                      {isSelf ? (
                        <span className="ml-2 rounded border border-zinc-700 px-1.5 py-0.5 text-[10px] text-zinc-400">
                          you
                        </span>
                      ) : null}
                    </td>
                    <td className="px-4 py-3 font-mono text-zinc-300">
                      {m.email}
                    </td>
                    <td className="px-4 py-3">
                      {canEditRow ? (
                        <select
                          aria-label={`Role for ${m.email}`}
                          disabled={mutatingMemberId === m.id}
                          value={m.role}
                          onChange={(e) => {
                            const nextRole = e.target.value as OrganizationRole;
                            if (nextRole !== m.role) {
                              setPendingRoleChange({ member: m, nextRole });
                            }
                          }}
                          className="rounded border border-zinc-800 bg-[#09090b] px-2 py-1 font-mono text-[11px] text-zinc-200 focus:border-indigo-500 focus:outline-none disabled:opacity-50"
                        >
                          {assignableRoles.map((r) => (
                            <option key={r} value={r}>
                              {r}
                            </option>
                          ))}
                        </select>
                      ) : (
                        <span className="font-mono text-indigo-300">
                          {m.role}
                        </span>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      <StatusBadge status={m.status} />
                    </td>
                    <td className="px-4 py-3 text-zinc-400">
                      {formatDate(m.created_at)}
                    </td>
                    {canManageMembers ? (
                      <td className="px-4 py-3 text-right">
                        {canEditRow ? (
                          <button
                            type="button"
                            aria-label={`Remove ${m.email}`}
                            disabled={mutatingMemberId === m.id}
                            onClick={() => setPendingRemove(m)}
                            className="inline-flex items-center gap-1 rounded border border-zinc-800 px-2 py-1 text-[11px] text-zinc-400 hover:border-red-500/40 hover:bg-red-500/10 hover:text-red-300 disabled:opacity-50"
                          >
                            <Trash2 className="h-3 w-3" />
                            Remove
                          </button>
                        ) : (
                          <span className="text-[11px] text-zinc-500">
                            Owner protected
                          </span>
                        )}
                      </td>
                    ) : null}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      <ConfirmDialog
        open={pendingRoleChange !== null}
        title="Confirm Role Change"
        description={
          pendingRoleChange
            ? `Change ${pendingRoleChange.member.full_name} (${pendingRoleChange.member.email}) from ${pendingRoleChange.member.role} to ${pendingRoleChange.nextRole}?`
            : ""
        }
        confirmLabel="Update Role"
        loading={mutatingMemberId !== null}
        onConfirm={confirmRoleChange}
        onCancel={() => setPendingRoleChange(null)}
      />

      <ConfirmDialog
        open={pendingRemove !== null}
        title="Remove Organization Member"
        description={
          pendingRemove
            ? `Revoke ${pendingRemove.full_name} (${pendingRemove.email}) from ${orgState.name}? They will immediately lose access to this organization's resources.`
            : ""
        }
        confirmLabel="Remove Member"
        destructive
        loading={mutatingMemberId !== null}
        onConfirm={confirmRemoveMember}
        onCancel={() => setPendingRemove(null)}
      />

      {isOrgAdmin ? <SecurityAuditPanel organizationId={orgState.id} /> : null}
    </div>
  );
}
