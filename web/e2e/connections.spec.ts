/** Data connections: an admin adds a REST API connection (served by a local mock API), tests it, imports an
 * endpoint with a refresh schedule; secrets are never shown back; planned connectors are labelled. */
import http from "node:http";
import type { AddressInfo } from "node:net";
import { expect, test } from "@playwright/test";

const stamp = Date.now().toString(36);
const ORDERS = Array.from({ length: 30 }, (_, i) => ({
  order_id: `SO-${1000 + i}`, order_date: `2026-0${1 + (i % 6)}-${String(1 + (i % 27)).padStart(2, "0")}`,
  customer: { name: `Customer ${i % 5}` }, amount: 100 + i * 7.5, updated_at: `2026-07-${String(1 + i).padStart(2, "0")}`,
}));

test("data connection: add, test, import with schedule", async ({ page }) => {
  const server = http.createServer((req, res) => {
    if (req.headers.authorization !== "Bearer e2e-token") { res.writeHead(401).end(); return; }
    const u = new URL(req.url ?? "/", "http://x");
    const pageNo = Number(u.searchParams.get("page") ?? "1");
    const size = Number(u.searchParams.get("per_page") ?? "100");
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ data: ORDERS.slice((pageNo - 1) * size, pageNo * size) }));
  });
  await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  try {
    await page.goto("/register");
    await page.getByLabel("Full name").fill("Con Nector");
    await page.getByLabel("Work email").fill(`conn-${stamp}@example.com`);
    await page.getByLabel("Password", { exact: true }).fill("Connector-pass-42!");
    await page.getByRole("button", { name: "Create account" }).click();
    await page.getByLabel("Organization name").fill(`Conn Org ${stamp}`);
    await page.getByRole("button", { name: "Continue" }).click();
    await expect(page).toHaveURL(/\/upload/);
    const uploadPath = new URL(page.url()).pathname;

    // the upload page points admins to settings
    await page.getByRole("link", { name: "Add one in Settings" }).click();
    const settings = page.getByTestId("connection-settings");
    await expect(settings.getByText("No data connections yet")).toBeVisible();
    await expect(settings.getByRole("listitem").filter({ hasText: "QuickBooks Online" }).getByText("Planned")).toBeVisible();

    await settings.getByRole("button", { name: "Add REST API (JSON)" }).click();
    const dlg = page.getByRole("dialog");
    await dlg.getByLabel("Name").fill("Shop orders API");
    await dlg.getByLabel("Base URL").fill(base);
    await dlg.getByLabel("Endpoint path (optional)").fill("/orders");
    await dlg.getByLabel("Authentication").selectOption("bearer");
    await dlg.getByLabel("Token / API key (optional)").fill("e2e-token");
    await dlg.getByLabel("Records path (optional)").fill("data");
    await dlg.getByLabel("Pagination").selectOption("page");
    await dlg.getByLabel("Page size (optional)").fill("10");
    await dlg.getByRole("button", { name: "Save and test" }).click();
    await expect(page.getByText(/Saved\. Connected\./)).toBeVisible();
    const row = settings.getByTestId("connection-row");
    await expect(row.getByText("Connected")).toBeVisible();
    await expect(page.locator("body")).not.toContainText("e2e-token");

    // editing keeps the stored token when the field is left empty
    await row.getByRole("button", { name: "Edit" }).click();
    await expect(page.getByRole("dialog").getByText("Stored encrypted. Leave empty to keep it.")).toBeVisible();
    await page.getByRole("dialog").getByRole("button", { name: "Save and test" }).click();
    await expect(page.getByRole("dialog")).toBeHidden();
    await expect(row.getByText("Connected")).toBeVisible();

    // import with a refresh schedule
    await page.goto(uploadPath);
    await page.getByRole("button", { name: "Choose data" }).click();
    const imp = page.getByRole("dialog");
    await expect(imp.getByText(/Fields: order_id, order_date, customer\.name/)).toBeVisible();
    await imp.getByText("Refresh on a schedule").click();
    await imp.getByLabel("Each refresh").selectOption("append");
    await expect(imp.getByText("Choose how to detect new rows")).toBeVisible();
    await expect(imp.getByRole("button", { name: "Import" })).toBeDisabled();
    await imp.getByLabel("Each refresh").selectOption("replace");
    await imp.getByRole("button", { name: "Import" }).click();
    await expect(page.getByText("Read 30 rows")).toBeVisible();
    await page.getByRole("button", { name: "Import & build dashboard" }).click();
    await expect(page.getByText(/30 rows · \d+ columns/)).toBeVisible({ timeout: 90_000 });
    await page.screenshot({ path: "test-results/connections.png", fullPage: true });
  } finally {
    server.close();
  }
});
