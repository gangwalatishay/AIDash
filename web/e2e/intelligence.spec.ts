/** Sales intelligence through the UI: upload CSV → Intelligence tab shows KPIs and evidence-backed findings →
 * remapping a column role recalculates the analysis. */
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test } from "@playwright/test";

const HERE = path.dirname(fileURLToPath(import.meta.url));

const SAMPLES = process.env.E2E_SAMPLES_DIR ?? path.resolve(HERE, "../../backend/tests/fixtures/data");
const stamp = Date.now().toString(36);

test("sales intelligence with evidence and role overrides", async ({ page }) => {
  await page.goto("/register");
  await page.getByLabel("Full name").fill("Ivy Intel");
  await page.getByLabel("Work email").fill(`intel-${stamp}@example.com`);
  await page.getByLabel("Password", { exact: true }).fill("Intel-secret-pass-42");
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByLabel("Organization name").fill(`Intel Org ${stamp}`);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page).toHaveURL(/\/upload/);
  await page.getByTestId("file-input").setInputFiles(path.join(SAMPLES, "sales_clean.csv"));
  await page.getByRole("button", { name: "Import & build dashboard" }).click();
  await expect(page).toHaveURL(/\/datasets\//);
  await expect(page.getByRole("heading", { name: "Data quality issues" })).toBeVisible({ timeout: 90_000 });

  await page.getByRole("tab", { name: "Intelligence" }).click();
  await expect(page).toHaveURL(/\/intelligence$/);
  const kpis = page.getByTestId("intel-kpis");
  await expect(kpis.getByText("Revenue", { exact: true })).toBeVisible();
  await expect(page.getByText("Implemented").first()).toBeVisible();
  const findings = page.getByTestId("intel-findings");
  await expect(findings.locator("li").first()).toBeVisible();
  await findings.getByRole("button", { name: "How this was calculated" }).first().click();
  await expect(findings.getByText(/sum of Revenue/).first()).toBeVisible();
  await page.screenshot({ path: "test-results/intelligence.png", fullPage: true });

  // forecasting: explainable method, reliability, intervals
  await page.getByRole("tab", { name: "Forecasting" }).click();
  const fc = page.getByTestId("forecast-report");
  await expect(fc.getByText(/reliability: /)).toBeVisible();
  await expect(fc.getByText("This is an estimate, not a certainty.", { exact: false })).toBeVisible();
  await expect(fc.getByRole("cell", { name: "Naive (last value)" })).toBeVisible();
  await fc.getByLabel("Horizon").selectOption("3");
  await expect(fc.getByText(/next 3 months/)).toBeVisible();
  await fc.locator(".h-80").first().screenshot({ path: "test-results/forecast-chart.png" });
  await page.getByRole("tab", { name: "Sales intelligence" }).click();

  // remove revenue → analysis falls back to units / explains what is missing
  await page.getByRole("button", { name: /Review \d+ roles/ }).click();
  await page.getByTestId("roles-editor").getByLabel("Revenue", { exact: true }).selectOption("");
  await expect(page.getByText("Column roles saved")).toBeVisible();
  await expect(kpis.getByText("Revenue", { exact: true })).toHaveCount(0);
  await page.getByTestId("roles-editor").getByRole("button", { name: "Auto" }).first().click();
  await expect(kpis.getByText("Revenue", { exact: true })).toBeVisible();
});
