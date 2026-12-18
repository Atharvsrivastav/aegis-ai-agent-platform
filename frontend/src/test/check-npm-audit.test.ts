import { describe, expect, it } from "vitest";
import {
  evaluateAuditReport,
  parseAuditJson,
  validateExceptions,
} from "../../scripts/check-npm-audit.mjs";

const BASE_EXCEPTION = {
  package: "zod",
  advisory_id: "GHSA-mrhx-c7xc-m3w5",
  severity: "high",
  affected_version: "3.25.76",
  justification: "Bounded parsing mitigation.",
  owner: "AEGIS Security",
  expires_at: "2027-01-31",
  review_status: "accepted_temporary",
};

const BASE_AUDIT = {
  vulnerabilities: {
    zod: {
      nodes: ["node_modules/zod"],
      via: [
        {
          url: "https://github.com/advisories/GHSA-mrhx-c7xc-m3w5",
          severity: "high",
          title: "Zod memory exhaustion",
        },
      ],
    },
  },
};

describe("check-npm-audit validator", () => {
  it("accepts a valid approved exception matching version and severity", () => {
    const map = validateExceptions({ exceptions: [BASE_EXCEPTION] }, "2026-12-19");
    const res = evaluateAuditReport(BASE_AUDIT, map, () => ["3.25.76"]);
    expect(res.unapproved).toEqual([]);
    expect(res.accepted).toHaveLength(1);
  });

  it("rejects an unapproved advisory", () => {
    const map = validateExceptions({ exceptions: [] }, "2026-12-19");
    const res = evaluateAuditReport(BASE_AUDIT, map, () => ["3.25.76"]);
    expect(res.unapproved).toHaveLength(1);
    expect(res.unapproved[0]).toContain("GHSA-mrhx-c7xc-m3w5");
  });

  it("rejects severity mismatch", () => {
    const map = validateExceptions(
      { exceptions: [{ ...BASE_EXCEPTION, severity: "moderate" }] },
      "2026-12-19",
    );
    const res = evaluateAuditReport(BASE_AUDIT, map, () => ["3.25.76"]);
    expect(res.unapproved[0]).toContain("severity mismatch");
  });

  it("rejects version mismatch", () => {
    const map = validateExceptions({ exceptions: [BASE_EXCEPTION] }, "2026-12-19");
    const res = evaluateAuditReport(BASE_AUDIT, map, () => ["3.25.75"]);
    expect(res.unapproved[0]).toContain("version mismatch");
  });

  it("rejects expired exception", () => {
    expect(() =>
      validateExceptions({ exceptions: [{ ...BASE_EXCEPTION, expires_at: "2026-01-01" }] }, "2026-12-19"),
    ).toThrow(/Expired/);
  });

  it("rejects invalid review_status", () => {
    expect(() =>
      validateExceptions({ exceptions: [{ ...BASE_EXCEPTION, review_status: "pending" }] }, "2026-12-19"),
    ).toThrow(/Invalid review_status/);
  });

  it("rejects duplicate exception records", () => {
    expect(() =>
      validateExceptions({ exceptions: [BASE_EXCEPTION, BASE_EXCEPTION] }, "2026-12-19"),
    ).toThrow(/Duplicate/);
  });

  it("checks every installed version when multiple versions exist", () => {
    const map = validateExceptions({ exceptions: [BASE_EXCEPTION] }, "2026-12-19");
    const res = evaluateAuditReport(BASE_AUDIT, map, () => ["3.25.76", "3.24.0"]);
    expect(res.accepted).toHaveLength(1);
    expect(res.unapproved).toHaveLength(1);
    expect(res.unapproved[0]).toContain("3.24.0");
  });

  it("fails on npm audit execution error object", () => {
    const map = validateExceptions({ exceptions: [BASE_EXCEPTION] }, "2026-12-19");
    expect(() => evaluateAuditReport({ error: { code: "ENOAUDIT" } }, map, () => [])).toThrow(
      /npm audit returned an error/,
    );
  });

  it("fails on malformed JSON output", () => {
    expect(() => parseAuditJson("not-json{")).toThrow(/Failed to parse npm audit JSON/);
  });
});
