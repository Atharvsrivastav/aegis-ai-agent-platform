import { aegisFetch } from "@/lib/api/client";
import type {
  OrganizationDetail,
  OrganizationMemberList,
} from "@/types/aegis";

export async function getCurrentOrganization(): Promise<OrganizationDetail> {
  return aegisFetch<OrganizationDetail>("/api/v1/organizations/current");
}

export async function getOrganizationMembers(): Promise<OrganizationMemberList> {
  return aegisFetch<OrganizationMemberList>(
    "/api/v1/organizations/current/members",
  );
}
