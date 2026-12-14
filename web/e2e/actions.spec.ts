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

test("approved actions: draft from a recommendation, edit, submit, approve, export", async ({ page }) => {
  await page.goto("/register");
  await page.getByLabel("Full name").fill("Avery Actions");
  await page.getByLabel("Work email").fill(`act-${stamp}@example.com`);
  await page.getByLabel("Password", { exact: true }).fill("Actions-pass-42!");
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByLabel("Organization name").fill(`Act Org ${stamp}`);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page).toHaveURL(/\/upload/);
  const uploadPath = new URL(page.url()).pathname;
  await importCsv(page, uploadPath, "item_sales.csv");
  await importCsv(page, uploadPath, "stock_levels.csv");
  await page.getByRole("tab", { name: "Intelligence" }).click();
  await page.getByLabel("Sales dataset for demand").selectOption({ label: "item_sales" });

  const rec = page.getByTestId("recommendations").getByTestId("rec-row").filter({ hasText: "Review reorder of 1 item" });
  await rec.getByRole("button", { name: "Details" }).click();
  await rec.getByRole("button", { name: "Draft action" }).click();

  await expect(page).toHaveURL(/\/actions\?open=/);
  await expect(page.getByText("Nothing is executed automatically")).toBeVisible();
  const det = page.getByTestId("action-detail");
  await expect(det.getByText("Based on the recommendation")).toBeVisible();
  await expect(det.getByText("Review reorder of 1 item", { exact: true })).toBeVisible();
  await expect(det.getByLabel("Line 1 product")).toHaveValue("SKU-FAST");
  await det.getByLabel("Line 1 quantity").fill("80");
  await expect(det.getByTestId("action-total")).toHaveText("800.00");
  await det.getByLabel("Supplier (optional)").fill("Acme Supplies");
  await det.getByRole("button", { name: "Submit for approval" }).click();
  await expect(det.getByText("Awaiting approval")).toBeVisible();
  await expect(det.getByLabel("Line 1 quantity")).toHaveCount(0); // no edits after submitting
  await expect(det.getByRole("cell", { name: "80", exact: true })).toBeVisible();

  // the only admin may approve their own request; it is flagged
  await det.getByRole("button", { name: "Approve" }).click();
  await expect(det.getByText("Self-approved (only admin)")).toBeVisible();
  await expect(det.getByRole("link", { name: "Export CSV" })).toHaveAttribute("href", /export\.csv$/);
  const history = det.getByTestId("action-history");
  await expect(history).toContainText("Submitted for approval");
  await expect(history).toContainText("Approved");
  await page.screenshot({ path: "test-results/actions.png", fullPage: true });
  const [download] = await Promise.all([page.waitForEvent("download"), det.getByRole("link", { name: "Export CSV" }).click()]);
  const text = await (await download.createReadStream()).toArray().then((c) => Buffer.concat(c).toString());
  expect(text.split("\n")[1].trim()).toBe("SKU-FAST,80.0,10.0,800.0,");
  await det.getByRole("button", { name: "Mark done" }).click();
  await expect(det.getByText("Done", { exact: true })).toBeVisible();
  await page.keyboard.press("Escape");
  await page.getByRole("tab", { name: /Closed/ }).click();
  await expect(page.getByTestId("action-row")).toContainText("800.00");
});
