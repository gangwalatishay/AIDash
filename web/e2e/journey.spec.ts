import { expect, test, type Page } from "@playwright/test";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));

/**
 * The full user journey from the build brief, against the real backend:
 * register → workspace → upload Excel → select sheets → inspect data → dashboard →
 * edit charts → filters → calculated field → save → refresh → persistence →
 * invite → viewer permissions → export → alert.
 */

const SAMPLES = process.env.E2E_SAMPLES_DIR ?? path.resolve(HERE, "../../backend/tests/fixtures/data");
const stamp = Date.now().toString(36);
const owner = { email: `owner-${stamp}@example.com`, password: "Correct-horse-42!", name: "Olivia Owner" };
const viewer = { email: `viewer-${stamp}@example.com`, password: "Viewer-secret-42!", name: "Victor Viewer" };

async function register(page: Page, u: typeof owner, path = "/register") {
  await page.goto(path);
  await page.getByLabel("Full name").fill(u.name);
  const email = page.getByLabel("Work email");
  if (!(await email.inputValue())) await email.fill(u.email);
  await page.getByLabel("Password", { exact: true }).fill(u.password);
  await page.getByRole("button", { name: "Create account" }).click();
}

test.describe.configure({ mode: "serial" });

test("complete journey", async ({ page, browser }) => {
  // 1. register
  await register(page, owner);
  // 2. create organization + workspace
  await expect(page).toHaveURL(/\/onboarding/);
  await page.getByLabel("Organization name").fill(`E2E Org ${stamp}`);
  await page.getByLabel("First workspace").fill("Sales");
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page).toHaveURL(/\/app\/[^/]+\/upload/);
  const orgPath = new URL(page.url()).pathname.replace(/\/upload$/, "");

  // 3. upload the multi-sheet Excel file
  await page.getByTestId("file-input").setInputFiles(path.join(SAMPLES, "Q3_Sales_Report.xlsx"));
  await expect(page).toHaveURL(/\/uploads\//);

  // 4. select sheets: the detected title banner must be skipped (header on row 4)
  await expect(page.getByRole("button", { name: "Use row 4 as header" })).toBeVisible();
  await expect(page.getByLabel("Import sheet Q3 Sales")).toBeChecked();
  await expect(page.getByLabel("Header row", { exact: true })).toHaveValue("4");
  await page.getByLabel("Dataset name").fill("Q3 Sales");
  await page.getByRole("button", { name: "Import & build dashboard" }).click();

  // 5. inspect data: profile + quality + raw rows
  await expect(page).toHaveURL(/\/datasets\//);
  await expect(page.getByRole("heading", { name: "Data quality issues" })).toBeVisible({ timeout: 90_000 });
  await expect(page.getByText("Rows", { exact: true }).first()).toBeVisible();
  await page.getByRole("tab", { name: "Data" }).click();
  await expect(page.getByText(/Showing [\d,]+ of [\d,]+ rows/)).toBeVisible();
  await expect(page.getByRole("columnheader", { name: "Region" })).toBeVisible();

  // 6. the generated dashboard renders real charts
  await page.getByRole("button", { name: "Open dashboard" }).click();
  await expect(page).toHaveURL(/\/dashboards\//);
  const dashUrl = page.url();
  await expect(page.locator(".widget-card").first()).toBeVisible();
  await expect(page.locator("canvas").first()).toBeVisible();

  // 9 (before 7 so the new field can be used). calculated field with live validation
  const datasetLink = page.getByRole("link", { name: "Q3 Sales", exact: true });
  await datasetLink.click();
  await page.getByRole("tab", { name: /Calculated fields/ }).click();
  await page.getByRole("button", { name: "New field" }).click();
  await page.getByLabel("Name").fill("Avg Order Value");
  await page.getByLabel(/^Formula/).fill("SUM([Revenue]) / COUNT()");
  await expect(page.getByText("Aggregate metric")).toBeVisible();
  await page.getByRole("button", { name: "Save field" }).click();
  await expect(page.getByText("SUM([Revenue]) / COUNT()")).toBeVisible();

  // 7. edit charts: rename one widget and switch its type
  await page.goto(dashUrl + "?edit=1");
  await expect(page.getByRole("button", { name: "Publish" })).toBeVisible();
  const card = page.locator(".widget-card").filter({ has: page.locator("canvas") }).first();
  await card.click({ position: { x: 40, y: 60 } });
  const panel = page.getByRole("complementary", { name: "Chart configuration" });
  await expect(panel).toBeVisible();
  await panel.getByLabel("Title").fill("E2E renamed chart");
  await panel.getByRole("radio", { name: "Bar", exact: true }).click();
  await page.getByRole("button", { name: "Undo (Ctrl+Z)" }).click();
  await page.getByRole("button", { name: "Redo (Ctrl+Shift+Z)" }).click();

  // 8. add a dashboard filter control
  await page.getByRole("button", { name: "Filters", exact: true }).click();
  const dlg = page.getByRole("dialog", { name: "Dashboard filters" });
  await dlg.getByRole("button", { name: "Add filter" }).click();
  await dlg.getByLabel("Field").last().selectOption("Region");
  await dlg.getByRole("button", { name: "Apply filters" }).click();

  // 10. save + publish
  await page.getByRole("button", { name: "Publish" }).click();
  await expect(page.getByText(/Published\./)).toBeVisible();

  // 11-12. refresh and verify persistence (view mode shows the published config)
  await page.goto(dashUrl);
  await page.reload();
  await expect(page.getByText("E2E renamed chart")).toBeVisible();
  const regionFilter = page.getByRole("button", { name: /^Region/ }).first();
  await expect(regionFilter).toBeVisible();
  // apply the filter as a viewer would
  await regionFilter.click();
  await page.getByRole("checkbox", { name: /^West/ }).click();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: /^Region.*West/ })).toBeVisible();

  // 15. export the dashboard as PDF (rendered server-side by the worker)
  const download = page.waitForEvent("download", { timeout: 120_000 });
  await page.getByRole("button", { name: "Export" }).click();
  await page.getByRole("menuitem", { name: "PDF report" }).click();
  const file = await download;
  expect(file.suggestedFilename()).toMatch(/\.pdf$/);

  // 16. configure an alert
  await page.goto(`${orgPath}/alerts`);
  await page.getByRole("button", { name: "New alert" }).first().click();
  const ad = page.getByRole("dialog", { name: "New alert" });
  await ad.getByLabel("Name").fill("Revenue too low");
  await ad.getByLabel("Dataset").selectOption({ label: "Q3 Sales" });
  await ad.getByLabel("Metric").selectOption({ label: "Revenue" });
  await ad.getByLabel("Threshold").fill("1000000000");
  await ad.getByLabel("Email recipients").fill("ops@example.com");
  await ad.getByRole("button", { name: "Save alert" }).click();
  await expect(page.getByText("Revenue too low", { exact: true })).toBeVisible();
  await expect(page.getByText("triggered", { exact: true })).toBeVisible();

  // 13. invite a viewer
  await page.goto(`${orgPath}/team`);
  await page.getByRole("button", { name: "Invite people" }).click();
  const inv = page.getByRole("dialog", { name: "Invite to organization" });
  await inv.getByLabel("Email").fill(viewer.email);
  await inv.getByLabel("Role").selectOption("viewer");
  await inv.getByRole("button", { name: "Send invitation" }).click();
  const link = await inv.getByLabel("Invitation link").inputValue();
  expect(link).toContain("/invite?token=");

  // 14. the viewer joins and cannot edit
  const ctx = await browser.newContext();
  const vp = await ctx.newPage();
  const invitePath = new URL(link).pathname + new URL(link).search;
  await vp.goto(invitePath);
  await vp.getByRole("button", { name: "Create account" }).click();
  await register(vp, viewer, vp.url().replace(/^https?:\/\/[^/]+/, ""));
  await expect(vp).toHaveURL(/\/invite\?token=/);
  await vp.getByRole("button", { name: "Accept invitation" }).click();
  await expect(vp).toHaveURL(new RegExp(orgPath));
  await vp.goto(dashUrl);
  await expect(vp.getByText("E2E renamed chart")).toBeVisible();
  await expect(vp.getByRole("button", { name: "Edit" })).toHaveCount(0);
  await expect(vp.getByRole("button", { name: "Share" })).toHaveCount(0);
  await expect(vp.getByRole("link", { name: "Upload" })).toHaveCount(0);
  // the API refuses edits even if the UI were bypassed
  const status = await vp.evaluate(async (u) => {
    const csrf = document.cookie.match(/aidash_csrf=([^;]+)/)?.[1] ?? "";
    const id = u.split("/dashboards/")[1];
    const org = u.split("/app/")[1].split("/")[0];
    const r = await fetch(`/api/orgs/${org}/dashboards/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json", "X-CSRF-Token": decodeURIComponent(csrf) }, body: JSON.stringify({ name: "hacked" }) });
    return r.status;
  }, dashUrl);
  expect(status).toBe(403);
  await ctx.close();
});
