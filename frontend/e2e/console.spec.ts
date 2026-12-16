import path from "node:path";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const E2E_EMAIL = "e2e-owner@aegis.local";
const E2E_PASSWORD = "E2eStrongPassword!99";
const E2E_FULL_NAME = "E2E Owner";
const E2E_ORG_NAME = "E2E Workspace";
const SCREENSHOT_DIR = path.resolve(__dirname, "..", "..", "docs", "screenshots", "m6-1");

let registeredUser = false;

async function signIn(page: Page) {
  await page.goto("/login");
  if (!registeredUser) {
    await page.getByRole("button", { name: "Create Account" }).click();
    await page.getByLabel("Full Name").fill(E2E_FULL_NAME);
    await page.getByLabel("Organization Name (optional)").fill(E2E_ORG_NAME);
    await page.getByLabel("Email Address").fill(E2E_EMAIL);
    await page.getByLabel("Password").fill(E2E_PASSWORD);
    await page.getByRole("button", { name: "Create Account & Sign In" }).click();
    await expect(page).toHaveURL(/\/overview/);
    registeredUser = true;
    return;
  }
  await page.getByLabel("Email Address").fill(E2E_EMAIL);
  await page.getByLabel("Password").fill(E2E_PASSWORD);
  await page.getByRole("button", { name: "Sign in to Console" }).click();
  await expect(page).toHaveURL(/\/overview/);
}

test.describe("AEGIS M7.1 Browser E2E, Identity, Security, Responsive & Accessibility", () => {
  test("Workflow 1: Identity login, org switcher, unauthorized org rejection, logout & replay", async ({
    browser,
  }) => {
    const context = await browser.newContext();
    const page = await context.newPage();

    // Ensure account exists via Create Account, then sign out to test invalid + valid login
    await signIn(page);
    await expect(page.getByLabel("Active organization")).toBeVisible();
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page).toHaveURL(/\/login/);

    // Invalid credentials
    await page.getByLabel("Email Address").fill(E2E_EMAIL);
    await page.getByLabel("Password").fill("wrong-password");
    await page.getByRole("button", { name: "Sign in to Console" }).click();
    await expect(page.getByText(/Invalid email or password/i)).toBeVisible();

    // Valid login
    await page.getByLabel("Email Address").fill(E2E_EMAIL);
    await page.getByLabel("Password").fill(E2E_PASSWORD);
    await page.getByRole("button", { name: "Sign in to Console" }).click();
    await expect(page).toHaveURL(/\/overview/);
    await expect(page.getByRole("heading", { name: "Platform Overview" })).toBeVisible();

    // Unauthorized organization switch must fail with 403
    const originHeaders = { Origin: "http://127.0.0.1:13000" };
    const badSwitch = await page.request.post("/api/auth/switch-organization", {
      headers: originHeaders,
      data: { organization_id: "00000000-0000-0000-0000-000000000001" },
    });
    expect(badSwitch.status()).toBe(403);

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
      headers: originHeaders,
      data: { name: "replay-blocked" },
    });
    expect(replayApi.status()).toBe(401);

    // Missing-Origin CSRF rejection
    const noOriginLogin = await page.request.post("/api/auth/login", {
      data: { email: E2E_EMAIL, password: "bad-attempt-rate-limit" },
    });
    expect(noOriginLogin.status()).toBe(403);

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

  test("Workflow 8: Login brute-force rate limit returns 429 and Retry-After", async ({
    request,
  }) => {
    const originHeaders = { Origin: "http://127.0.0.1:13000" };
    for (let i = 0; i < 5; i += 1) {
      const r = await request.post("/api/auth/login", {
        headers: originHeaders,
        data: { email: E2E_EMAIL, password: "wrong-rate-limit-password" },
      });
      expect(r.status()).toBe(401);
    }
    const blocked = await request.post("/api/auth/login", {
      headers: originHeaders,
      data: { email: E2E_EMAIL, password: "wrong-rate-limit-password" },
    });
    expect(blocked.status()).toBe(429);
    expect(Number(blocked.headers()["retry-after"])).toBeGreaterThanOrEqual(1);
  });
});
