import { describe, expect, it } from "vitest";
import {
  AEGIS_PERMISSIONS,
  hasAnyPermission,
  hasPermission,
} from "@/lib/auth/permissions";

describe("Frontend RBAC permission helpers", () => {
  it("checks single and multi-permission sets accurately", () => {
    const viewerPerms = [
      AEGIS_PERMISSIONS.AGENTS_READ,
      AEGIS_PERMISSIONS.OBSERVABILITY_READ,
      AEGIS_PERMISSIONS.COSTS_READ,
    ];

    expect(hasPermission(viewerPerms, AEGIS_PERMISSIONS.AGENTS_READ)).toBe(true);
    expect(hasPermission(viewerPerms, AEGIS_PERMISSIONS.AGENTS_EXECUTE)).toBe(
      false,
    );
    expect(hasPermission(undefined, AEGIS_PERMISSIONS.AGENTS_READ)).toBe(false);

    expect(
      hasAnyPermission(viewerPerms, [
        AEGIS_PERMISSIONS.MEMBERS_MANAGE,
        AEGIS_PERMISSIONS.AGENTS_READ,
      ]),
    ).toBe(true);
    expect(
      hasAnyPermission(viewerPerms, [
        AEGIS_PERMISSIONS.MEMBERS_MANAGE,
        AEGIS_PERMISSIONS.ORG_ADMIN,
      ]),
    ).toBe(false);
  });
});
