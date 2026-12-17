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

  try {
    const [organization, memberList] = await Promise.all([
      getCurrentOrganization(),
      getOrganizationMembers(),
    ]);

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
  } catch (err) {
    const message =
      err instanceof Error
        ? err.message
        : "Unable to load organization details.";
    return (
      <div className="space-y-6">
        <PageHeader
          title="Organization & Members"
          description="Manage active workspace identity, membership roles, and RBAC permissions."
        />
        <ErrorBanner detail={message} />
      </div>
    );
  }
}
