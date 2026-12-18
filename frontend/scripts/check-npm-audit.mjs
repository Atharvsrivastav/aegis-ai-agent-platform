import { execSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendDir = path.resolve(__dirname, "..");
const exceptionsPath = path.resolve(frontendDir, "..", "docs", "security", "vulnerability-exceptions.json");

const REQUIRED_FIELDS = [
  "package",
  "advisory_id",
  "severity",
  "affected_version",
  "justification",
  "owner",
  "expires_at",
  "review_status",
];

function fail(message) {
  console.error(`ERROR: ${message}`);
  process.exit(1);
}

function resolveInstalledVersion(pkgName, nodes) {
  const directPath = path.join(frontendDir, "node_modules", pkgName, "package.json");
  if (nodes && nodes.length > 0) {
    const nestedPath = path.join(frontendDir, nodes[0], "package.json");
    if (fs.existsSync(nestedPath)) {
      return JSON.parse(fs.readFileSync(nestedPath, "utf8")).version;
    }
  }
  if (fs.existsSync(directPath)) {
    return JSON.parse(fs.readFileSync(directPath, "utf8")).version;
  }
  return null;
}

if (!fs.existsSync(exceptionsPath)) {
  fail(`Missing exceptions file at ${exceptionsPath}`);
}

const exceptionsDoc = JSON.parse(fs.readFileSync(exceptionsPath, "utf8"));
if (!Array.isArray(exceptionsDoc.exceptions)) {
  fail("vulnerability-exceptions.json must contain an 'exceptions' array.");
}

const today = new Date().toISOString().slice(0, 10);
const exceptionMap = new Map();
for (const entry of exceptionsDoc.exceptions) {
  for (const field of REQUIRED_FIELDS) {
    if (!entry[field] || typeof entry[field] !== "string" || !entry[field].trim()) {
      fail(`Exception entry missing required field '${field}': ${JSON.stringify(entry)}`);
    }
  }
  if (entry.expires_at < today) {
    fail(
      `Expired vulnerability exception for ${entry.package} (${entry.advisory_id}): expired ${entry.expires_at} (today ${today}).`,
    );
  }
  const key = `${entry.package}::${entry.advisory_id}`;
  exceptionMap.set(key, entry);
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
    fail(`npm audit failed to execute cleanly: ${err?.message ?? String(err)}`);
  }
}

let audit;
try {
  audit = JSON.parse(rawOutput);
} catch (err) {
  fail(`Failed to parse npm audit JSON output: ${err?.message ?? String(err)}`);
}

if (audit.error) {
  fail(`npm audit returned an error: ${JSON.stringify(audit.error)}`);
}

const unapproved = [];
const accepted = [];

for (const [pkgName, vuln] of Object.entries(audit.vulnerabilities ?? {})) {
  const advisoryObjs = (vuln.via ?? []).filter((item) => typeof item === "object" && item !== null);
  for (const adv of advisoryObjs) {
    if (adv.severity !== "high" && adv.severity !== "critical") {
      continue;
    }
    const advisoryId = String(adv.url ?? "").split("/").pop();
    const installedVersion = resolveInstalledVersion(pkgName, vuln.nodes);
    const key = `${pkgName}::${advisoryId}`;
    const exc = exceptionMap.get(key);
    if (!exc) {
      unapproved.push(`${pkgName}@${installedVersion ?? "unknown"} (${advisoryId}, ${adv.severity}): ${adv.title}`);
      continue;
    }
    if (!installedVersion || exc.affected_version !== installedVersion) {
      unapproved.push(
        `${pkgName}@${installedVersion ?? "unknown"} (${advisoryId}): version mismatch against exception affected_version=${exc.affected_version}`,
      );
      continue;
    }
    accepted.push(
      `EXCEPTED [${exc.severity.toUpperCase()}] ${pkgName}@${installedVersion} ${advisoryId} (owner=${exc.owner}, expires=${exc.expires_at}, status=${exc.review_status})`,
    );
  }
}

for (const line of accepted) {
  console.log(line);
}

if (unapproved.length > 0) {
  console.error("Unapproved high/critical npm vulnerabilities detected:");
  for (const line of unapproved) {
    console.error(`  - ${line}`);
  }
  process.exit(1);
}

console.log(`npm audit gate passed (${accepted.length} explicitly excepted high/critical advisories, 0 unapproved).`);
