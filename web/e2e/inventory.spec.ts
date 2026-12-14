/** Inventory intelligence: upload stock + sales, link them, see stock-out risk and reorder suggestions. */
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
  await expect(page.getByRole("heading", { name: "Data quality issues" }).or(page.getByText("No issues found"))).toBeVisible({ timeout: 90_000 });
}

test("inventory intelligence with linked sales", async ({ page }) => {
  await page.goto("/register");
  await page.getByLabel("Full name").fill("Ines Inventory");
  await page.getByLabel("Work email").fill(`inv-${stamp}@example.com`);
  await page.getByLabel("Password", { exact: true }).fill("Inventory-pass-42");
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByLabel("Organization name").fill(`Inv Org ${stamp}`);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page).toHaveURL(/\/upload/);
  const uploadPath = new URL(page.url()).pathname;
  await importCsv(page, uploadPath, "item_sales.csv");
  await importCsv(page, uploadPath, "stock_levels.csv");

  await page.getByRole("tab", { name: "Intelligence" }).click();
  await expect(page.getByRole("tab", { name: "Inventory intelligence", selected: true })).toBeVisible();
  const report = page.getByTestId("inventory-report");
  await expect(report.getByTestId("intel-kpis").getByText("Stock value")).toBeVisible();
  await expect(report.getByText(/No sales\/demand data is linked/)).toBeVisible();
  await expect(report.getByText(/1 item has not moved in over 180 days/)).toBeVisible();
  await expect(page.getByText("Experimental").first()).toBeVisible(); // the AI analyst stays labelled experimental

  await page.getByLabel("Sales dataset for demand").selectOption({ label: "item_sales" });
  await expect(report.getByText(/2 of 4 items matched/)).toBeVisible();
  await expect(report.getByText("1 item may run out before a new order arrives")).toBeVisible();
  const reorder = page.getByTestId("reorder-table");
  await expect(reorder.getByText("Nothing is ordered automatically", { exact: false })).toBeVisible();
  await expect(reorder.getByRole("row", { name: /SKU-FAST/ })).toContainText("100");
  // recommendation with all its parts, accepted with a note
  const rec = page.getByTestId("recommendations").getByTestId("rec-row").filter({ hasText: "Review reorder of 1 item" });
  await expect(rec).toContainText("Estimated purchase value 1,000");
  await rec.getByRole("button", { name: "Details" }).click();
  await expect(rec.getByText("Recommended action")).toBeVisible();
  await expect(rec.getByText("Why this confidence")).toBeVisible();
  await expect(rec.getByText("Nothing is ordered automatically.", { exact: false })).toBeVisible();
  await rec.getByLabel("Decision note").fill("Raised with Acme");
  await rec.getByRole("button", { name: "Accept" }).click();
  await expect(page.getByTestId("recommendations").getByTestId("rec-row").filter({ hasText: "Review reorder" })).toHaveCount(0);
  await page.getByRole("button", { name: /Show 1 decided/ }).click();
  await expect(page.getByTestId("recommendations").getByText("Accepted")).toBeVisible();
  await page.screenshot({ path: "test-results/inventory.png", fullPage: true });
});
