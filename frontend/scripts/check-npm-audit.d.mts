export interface VulnerabilityException {
  package: string;
  advisory_id: string;
  severity: string;
  affected_version: string;
  justification: string;
  owner: string;
  expires_at: string;
  review_status: string;
}

export function validateExceptions(
  exceptionsDoc: { exceptions: VulnerabilityException[] },
  today?: string,
): Map<string, VulnerabilityException>;

export function evaluateAuditReport(
  audit: unknown,
  exceptionMap: Map<string, VulnerabilityException>,
  resolveVersionsFn: (pkgName: string, nodes?: string[]) => Array<string | null>,
): { accepted: string[]; unapproved: string[] };

export function parseAuditJson(rawOutput: string): unknown;
