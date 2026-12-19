import type { Metadata } from "next";
import { PageHeader } from "@/components/layout/page-header";
import { ErrorBanner } from "@/components/feedback/states";
import { OrganizationConsoleClient } from "@/features/organization/organization-console-client";
import {
  getCurrentOrganization,
  getOrganizationMembers,
} from "@/lib/api/organization.api";
import { requireOperatorSession } from "@/lib/auth/session";

export const metadata: Metadata = {
  title: "Organization & Members",
};

export default async function OrganizationPage() {
  const session = await requireOperatorSession();

  const dataRes = await Promise.all([
    getCurrentOrganization(),
    getOrganizationMembers(),
  ]).catch((err: unknown) =>
    err instanceof Error ? err : new Error("Unable to load organization details."),
  );

  if (dataRes instanceof Error) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Organization & Members"
          description="Manage active workspace identity, membership roles, and RBAC permissions."
        />
        <ErrorBanner detail={dataRes.message} />
      </div>
    );
  }

  const [organization, memberList] = dataRes;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Organization & Members"
        description="Manage active workspace identity, membership roles, and RBAC permissions."
      />
      <OrganizationConsoleClient
        organization={organization}
        initialMembers={memberList.items}
        permissions={session.permissions}
        currentUserId={session.user.id}
      />
    </div>
  );
}
