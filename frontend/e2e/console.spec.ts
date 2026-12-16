import path from "node:path";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const OPERATOR_PASSPHRASE =
  process.env.AEGIS_CONSOLE_ACCESS_SECRET || "e2e_console_pass_999";
const SCREENSHOT_DIR = path.resolve(__dirname, "..", "..", "docs", "screenshots", "m6-1");

async function signIn(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Operator Passphrase").fill(OPERATOR_PASSPHRASE);
  await page.getByRole("button", { name: "Sign in to Console" }).click();
  await expect(page).toHaveURL(/\/overview/);
}

test.describe("AEGIS M6.1 Browser E2E, Security, Responsive & Accessibility", () => {
  test("Workflow 1: Authentication, logout revocation, cookie replay rejection & rate limit", async ({
    browser,
  }) => {
    const context = await browser.newContext();
    const page = await context.newPage();

    // Invalid credentials
    await page.goto("/login");
    await page.getByLabel("Operator Passphrase").fill("wrong-passphrase");
    await page.getByRole("button", { name: "Sign in to Console" }).click();
    await expect(page.getByText(/Invalid operator credentials/i)).toBeVisible();

    // Valid login
    await page.getByLabel("Operator Passphrase").fill(OPERATOR_PASSPHRASE);
    await page.getByRole("button", { name: "Sign in to Console" }).click();
    await expect(page).toHaveURL(/\/overview/);
    await expect(page.getByRole("heading", { name: "Platform Overview" })).toBeVisible();

    // Save cookie before logout to test server-side revocation / replay rejection
    const cookiesBeforeLogout = await context.cookies();
    const sessionCookie = cookiesBeforeLogout.find(
      (c) => c.name === "aegis_console_session",
    );
    expect(sessionCookie).toBeDefined();
    expect(sessionCookie?.httpOnly).toBe(true);

    // Logout
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page).toHaveURL(/\/login/);

    // Protected route redirects when logged out
    await page.goto("/overview");
    await expect(page).toHaveURL(/\/login/);

    // Replay old session cookie -> must be rejected by server-side revocation
    await context.addCookies([sessionCookie!]);
    await page.goto("/overview");
    await expect(page).toHaveURL(/\/login/);

    const replayApi = await page.request.post("/api/console/agents", {
      data: { name: "replay-blocked" },
    });
    expect([401, 403]).toContain(replayApi.status());

    // Rate-limit check (6th consecutive wrong passphrase returns 429 + Retry-After)
    const originHeaders = { Origin: "http://127.0.0.1:13000" };
    const noOriginLogin = await page.request.post("/api/auth/login", {
      data: { passphrase: "bad-attempt-rate-limit" },
    });
    expect(noOriginLogin.status()).toBe(403);

    for (let i = 0; i < 5; i += 1) {
      const r = await page.request.post("/api/auth/login", {
        headers: originHeaders,
        data: { passphrase: "bad-attempt-rate-limit" },
      });
      expect(r.status()).toBe(401);
    }
    const blocked = await page.request.post("/api/auth/login", {
      headers: originHeaders,
      data: { passphrase: "bad-attempt-rate-limit" },
    });
    expect(blocked.status()).toBe(429);
    expect(Number(blocked.headers()["retry-after"])).toBeGreaterThanOrEqual(1);

    // Clear rate limit with valid login
    const ok = await page.request.post("/api/auth/login", {
      headers: originHeaders,
      data: { passphrase: OPERATOR_PASSPHRASE },
    });
    expect(ok.status()).toBe(200);

    await context.close();
  });

  test("Workflows 2-7: Agents, Executions, Traces, Evaluations, Tools, Jobs, Costs, Settings", async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    const serverErrors: string[] = [];
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });
    page.on("response", (res) => {
      if (res.status() >= 500 && !res.url().includes("/health/orchestration")) {
        serverErrors.push(`${res.status()} ${res.url()}`);
      }
    });

    await signIn(page);

    // Workflow 2: Create agent, edit config, run synchronously
    const agentName = `pw-agent-${Date.now()}`;
    await page.goto("/agents");
    await page.getByRole("button", { name: "Register Agent" }).click();
    await page.getByPlaceholder("support-triage-agent").fill(agentName);
    await page.getByRole("button", { name: "Create Agent" }).click();
    await expect(page.getByRole("link", { name: agentName })).toBeVisible();

    await page.getByRole("link", { name: agentName }).click();
    await expect(page).toHaveURL(/\/agents\/[0-9a-f-]+/);
    const agentUrl = page.url();
    const agentId = agentUrl.split("/").pop()!;

    // Edit description & save
    await page.getByRole("button", { name: "Save Changes" }).click();

    // Execute agent synchronously
    await page.getByPlaceholder("Enter prompt to execute...").fill("Hello Playwright");
    await page.getByRole("button", { name: "Run Synchronously" }).click();
    await expect(page.locator("table tbody tr").first()).toBeVisible({ timeout: 15_000 });

    // Workflow 3: Executions & Traces
    await page.goto("/executions");
    await page.locator("table tbody tr td a").first().click();
    await expect(page).toHaveURL(/\/executions\/[0-9a-f-]+/);
    await expect(page.getByText("Input Summary")).toBeVisible();
    await page.getByRole("link", { name: "Inspect Trace" }).click();
    await expect(page).toHaveURL(/\/traces\/.+/);
    await expect(page.getByText(/Execution Span Hierarchy/)).toBeVisible();
    await page.getByRole("button", { name: "Copy Trace ID" }).click();

    // Workflow 4 & 6: Evaluations -> Queue Job -> Cancel Job
    const dsName = `pw-ds-${Date.now()}`;
    await page.goto("/evaluations");
    await page.getByRole("button", { name: "New Dataset" }).click();
    await page.getByPlaceholder("support-regression-v1").fill(dsName);
    await page.getByRole("button", { name: "Create" }).click();
    await expect(page.getByRole("link", { name: dsName })).toBeVisible();
    await page.getByRole("link", { name: dsName }).click();
    await expect(page).toHaveURL(/\/evaluations\/datasets\/[0-9a-f-]+/);

    await page.getByPlaceholder("case-key-1").fill("pw-case-1");
    await page.getByPlaceholder("Target agent input prompt...").fill("Say ok");
    await page.getByRole("button", { name: "Add Case" }).click();
    await expect(page.getByText("pw-case-1", { exact: true })).toBeVisible();

    await page.getByRole("button", { name: "Queue Evaluation Job" }).click();
    await expect(page).toHaveURL(/\/jobs\/[0-9a-f-]+/);
    await page.getByRole("button", { name: "Cancel Job" }).click();
    await page.getByRole("button", { name: "Confirm Cancel" }).click();
    await expect(page.getByText("cancelled").first()).toBeVisible();

    await page.goto("/jobs/workers");
    await expect(page.getByRole("heading", { name: "Worker Fleet" })).toBeVisible();

    // Workflow 5: Tool Security
    await page.goto(`/tools/policies/${agentId}`);
    await page.getByRole("button", { name: "Apply Policy" }).click();
    await page.getByRole("button", { name: "Confirm Allow" }).click();
    await expect(page.getByText("allow").first()).toBeVisible();

    await page.goto("/tools");
    await expect(page.getByText("Registered Built-In Tools")).toBeVisible();

    // Workflow 7: Cost Intelligence & Settings
    await page.goto("/costs");
    await expect(page.getByRole("heading", { name: "Cost Intelligence" })).toBeVisible();
    await page.goto("/settings");
    await expect(page.getByText("Backend Connectivity")).toBeVisible();

    expect(consoleErrors).toEqual([]);
    expect(serverErrors).toEqual([]);
  });

  test("Responsive viewports, screenshots, and axe-core accessibility audit", async ({
    page,
  }) => {
    await signIn(page);

    const routes = [
      { path: "/overview", name: "overview" },
      { path: "/agents", name: "agents" },
      { path: "/executions", name: "executions" },
      { path: "/traces", name: "traces" },
      { path: "/evaluations", name: "evaluations" },
      { path: "/tools", name: "tools" },
      { path: "/jobs", name: "jobs" },
      { path: "/costs", name: "costs" },
      { path: "/settings", name: "settings" },
    ];

    const viewports = [
      { name: "desktop-1440", width: 1440, height: 900 },
      { name: "laptop-1366", width: 1366, height: 768 },
      { name: "tablet-768", width: 768, height: 1024 },
      { name: "mobile-390", width: 390, height: 844 },
      { name: "mobile-360", width: 360, height: 800 },
    ];

    for (const vp of viewports) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.goto("/overview");
      const hasOverflow = await page.evaluate(
        () => document.documentElement.scrollWidth > window.innerWidth + 1,
      );
      expect(hasOverflow, `Horizontal overflow at ${vp.name}`).toBe(false);
    }

    // Desktop screenshots + axe checks across all 9 routes
    await page.setViewportSize({ width: 1440, height: 900 });
    for (const r of routes) {
      await page.goto(r.path);
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, `desktop-${r.name}.png`),
        fullPage: false,
      });

      const axeResults = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa"])
        .analyze();
      const seriousOrCritical = axeResults.violations.filter(
        (v) => v.impact === "critical" || v.impact === "serious",
      );
      expect(
        seriousOrCritical,
        `A11y violations on ${r.path}: ${JSON.stringify(seriousOrCritical.map((v) => v.id))}`,
      ).toEqual([]);
    }

    // Mobile screenshots (390x844)
    await page.setViewportSize({ width: 390, height: 844 });
    for (const r of routes) {
      await page.goto(r.path);
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, `mobile-${r.name}.png`),
        fullPage: false,
      });
    }
  });
});
