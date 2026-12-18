import { execSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const REQUIRED_FIELDS = [
  "package",
  "advisory_id",
  "severity",
  "affected_version",
  "justification",
  "owner",
  "expires_at",
  "review_status",
];

export const ALLOWED_REVIEW_STATUSES = new Set(["accepted_temporary"]);

export function validateExceptions(exceptionsDoc, today = new Date().toISOString().slice(0, 10)) {
  if (!exceptionsDoc || !Array.isArray(exceptionsDoc.exceptions)) {
    throw new Error("vulnerability-exceptions.json must contain an 'exceptions' array.");
  }

  const exceptionMap = new Map();
  for (const entry of exceptionsDoc.exceptions) {
    for (const field of REQUIRED_FIELDS) {
      if (!entry[field] || typeof entry[field] !== "string" || !entry[field].trim()) {
        throw new Error(`Exception entry missing required field '${field}': ${JSON.stringify(entry)}`);
      }
    }
    if (!ALLOWED_REVIEW_STATUSES.has(entry.review_status)) {
      throw new Error(
        `Invalid review_status '${entry.review_status}' for ${entry.package} (${entry.advisory_id}).`,
      );
    }
    if (entry.expires_at < today) {
      throw new Error(
        `Expired vulnerability exception for ${entry.package} (${entry.advisory_id}): expired ${entry.expires_at} (today ${today}).`,
      );
    }
    const key = `${entry.package}::${entry.advisory_id}`;
    if (exceptionMap.has(key)) {
      throw new Error(`Duplicate vulnerability exception entry for ${key}.`);
    }
    exceptionMap.set(key, entry);
  }
  return exceptionMap;
}

export function resolveInstalledVersions(pkgName, nodes, frontendDir) {
  const versions = [];
  if (Array.isArray(nodes) && nodes.length > 0) {
    for (const nodePath of nodes) {
      const nestedPath = path.join(frontendDir, nodePath, "package.json");
      if (fs.existsSync(nestedPath)) {
        versions.push(JSON.parse(fs.readFileSync(nestedPath, "utf8")).version);
      } else {
        versions.push(null);
      }
    }
    return versions;
  }
  const directPath = path.join(frontendDir, "node_modules", pkgName, "package.json");
  if (fs.existsSync(directPath)) {
    return [JSON.parse(fs.readFileSync(directPath, "utf8")).version];
  }
  return [null];
}

export function evaluateAuditReport(audit, exceptionMap, resolveVersionsFn) {
  if (!audit || typeof audit !== "object") {
    throw new Error("Invalid npm audit JSON report.");
  }
  if (audit.error) {
    throw new Error(`npm audit returned an error: ${JSON.stringify(audit.error)}`);
  }

  const unapproved = [];
  const accepted = [];

  for (const [pkgName, vuln] of Object.entries(audit.vulnerabilities ?? {})) {
    const advisoryObjs = (vuln.via ?? []).filter((item) => typeof item === "object" && item !== null);
    const installedVersions = resolveVersionsFn(pkgName, vuln.nodes);

    for (const adv of advisoryObjs) {
      if (adv.severity !== "high" && adv.severity !== "critical") {
        continue;
      }
      const advisoryId = String(adv.url ?? "").split("/").pop();
      if (!advisoryId) {
        unapproved.push(`${pkgName}: missing advisory ID (${adv.severity})`);
        continue;
      }
      const key = `${pkgName}::${advisoryId}`;
      const exc = exceptionMap.get(key);
      if (!exc) {
        unapproved.push(
          `${pkgName} (${advisoryId}, ${adv.severity}): ${adv.title ?? "unapproved advisory"}`,
        );
        continue;
      }
      if (exc.severity !== adv.severity) {
        unapproved.push(
          `${pkgName} (${advisoryId}): severity mismatch (exception=${exc.severity}, actual=${adv.severity})`,
        );
        continue;
      }
      if (!installedVersions.length) {
        unapproved.push(`${pkgName} (${advisoryId}): unable to resolve installed version`);
        continue;
      }
      for (const ver of installedVersions) {
        if (!ver || exc.affected_version !== ver) {
          unapproved.push(
            `${pkgName}@${ver ?? "unknown"} (${advisoryId}): version mismatch against exception affected_version=${exc.affected_version}`,
          );
        } else {
          accepted.push(
            `EXCEPTED [${exc.severity.toUpperCase()}] ${pkgName}@${ver} ${advisoryId} (owner=${exc.owner}, expires=${exc.expires_at}, status=${exc.review_status})`,
          );
        }
      }
    }
  }

  return { accepted, unapproved };
}

export function parseAuditJson(rawOutput) {
  try {
    return JSON.parse(rawOutput);
  } catch (err) {
    throw new Error(`Failed to parse npm audit JSON output: ${err?.message ?? String(err)}`);
  }
}

function runCli() {
  const __dirname = path.dirname(fileURLToPath(import.meta.url));
  const frontendDir = path.resolve(__dirname, "..");
  const exceptionsPath = path.resolve(
    frontendDir,
    "..",
    "docs",
    "security",
    "vulnerability-exceptions.json",
  );

  if (!fs.existsSync(exceptionsPath)) {
    console.error(`ERROR: Missing exceptions file at ${exceptionsPath}`);
    process.exit(1);
  }

  let exceptionMap;
  try {
    const exceptionsDoc = JSON.parse(fs.readFileSync(exceptionsPath, "utf8"));
    exceptionMap = validateExceptions(exceptionsDoc);
  } catch (err) {
    console.error(`ERROR: ${err?.message ?? String(err)}`);
    process.exit(1);
  }

  let rawOutput;
  try {
    rawOutput = execSync("npm audit --json", {
      cwd: frontendDir,
      encoding: "utf8",
      maxBuffer: 10 * 1024 * 1024,
    });
  } catch (err) {
    if (err && typeof err.stdout === "string" && err.stdout.trim().startsWith("{")) {
      rawOutput = err.stdout;
    } else {
      console.error(`ERROR: npm audit failed to execute cleanly: ${err?.message ?? String(err)}`);
      process.exit(1);
    }
  }

  let result;
  try {
    const audit = parseAuditJson(rawOutput);
    result = evaluateAuditReport(audit, exceptionMap, (pkgName, nodes) =>
      resolveInstalledVersions(pkgName, nodes, frontendDir),
    );
  } catch (err) {
    console.error(`ERROR: ${err?.message ?? String(err)}`);
    process.exit(1);
  }

  for (const line of result.accepted) {
    console.log(line);
  }

  if (result.unapproved.length > 0) {
    console.error("Unapproved high/critical npm vulnerabilities detected:");
    for (const line of result.unapproved) {
      console.error(`  - ${line}`);
    }
    process.exit(1);
  }

  console.log(
    `npm audit gate passed (${result.accepted.length} explicitly excepted high/critical advisories, 0 unapproved).`,
  );
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  runCli();
}
