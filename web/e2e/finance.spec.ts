/** Financial intelligence: a monthly P&L ledger and a receivables list. */
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test, type Page } from "@playwright/test";

const HERE = path.dirname(fileURLToPath(import.meta.url));

const SAMPLES = process.env.E2E_SAMPLES_DIR ?? path.resolve(HERE, "../../backend/tests/fixtures/data");
const stamp = Date.now().toString(36);

async function importCsv(page: Page, uploadPath: string, file: string) {
  await page.goto(uploadPath);
  await page.getByTestId("file-input").setInputFiles(path.join(SAMPLES, file));
  await page.getByRole("button", { name: "Import & build dashboard" }).click();
  await expect(page.getByRole("tab", { name: "Intelligence" })).toBeVisible({ timeout: 90_000 });
  await expect(page.getByText(/rows · \d+ columns/)).toBeVisible({ timeout: 90_000 });
}

test("financial intelligence: P&L and receivables", async ({ page }) => {
  await page.goto("/register");
  await page.getByLabel("Full name").fill("Fin Ance");
  await page.getByLabel("Work email").fill(`fin-${stamp}@example.com`);
  await page.getByLabel("Password", { exact: true }).fill("Finance-pass-42!");
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByLabel("Organization name").fill(`Fin Org ${stamp}`);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page).toHaveURL(/\/upload/);
  const uploadPath = new URL(page.url()).pathname;

  await importCsv(page, uploadPath, "monthly_pnl.csv");
  await page.getByRole("tab", { name: "Intelligence" }).click();
  await page.getByRole("tab", { name: "Financial intelligence" }).click();
  const rep = page.getByTestId("finance-report");
  await expect(rep.getByText("Comparing")).toContainText("Jun 2025");
  await expect(rep.getByTestId("intel-kpis").getByText("Net profit")).toBeVisible();
  await expect(rep.getByText(/'Marketing' spending rose 500.0% in Jun 2025/)).toBeVisible();
  await page.screenshot({ path: "test-results/finance.png", fullPage: true });

  await importCsv(page, uploadPath, "receivables.csv");
  await page.getByRole("tab", { name: "Intelligence" }).click();
  await expect(page.getByRole("tab", { name: "Financial intelligence", selected: true })).toBeVisible();
  const ageing = page.getByTestId("ageing-card");
  await expect(ageing.getByRole("row", { name: /Over 90 days overdue/ })).toContainText("4,000");
});
