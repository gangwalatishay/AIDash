/** AI analyst UI. The server in E2E has no ANTHROPIC_API_KEY, so the real disabled state is checked first; the answer
 * rendering is then checked with the two API responses mocked (no model is called in this test). */
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test } from "@playwright/test";

const HERE = path.dirname(fileURLToPath(import.meta.url));

const SAMPLES = process.env.E2E_SAMPLES_DIR ?? path.resolve(HERE, "../../backend/tests/fixtures/data");
const stamp = Date.now().toString(36);

test("analyst: honest disabled state, grounded answer rendering, withheld answer", async ({ page }) => {
  await page.goto("/register");
  await page.getByLabel("Full name").fill("Ada Analyst");
  await page.getByLabel("Work email").fill(`ada-${stamp}@example.com`);
  await page.getByLabel("Password", { exact: true }).fill("Analyst-pass-42!");
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByLabel("Organization name").fill(`AI Org ${stamp}`);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page).toHaveURL(/\/upload/);
  await page.getByTestId("file-input").setInputFiles(path.join(SAMPLES, "sales_clean.csv"));
  await page.getByRole("button", { name: "Import & build dashboard" }).click();
  await expect(page.getByRole("heading", { name: "Data quality issues" })).toBeVisible({ timeout: 90_000 });
  await page.getByRole("tab", { name: "Intelligence" }).click();
  const panel = page.getByTestId("analyst-panel");
  await expect(panel.getByText("Experimental")).toBeVisible();
  await expect(panel.getByText("Not available on this server")).toBeVisible();
  await expect(panel.getByLabel("Question")).toHaveCount(0);

  // ---- mocked from here: pretend the server has a key and the org turned the analyst on
  await page.route(/\/api\/orgs\/[^/]+$/, async (route) => {
    const res = await route.fetch();
    const body = await res.json();
    body.capabilities.ai_analyst = true;
    body.organization.settings.ai_analyst = true;
    await route.fulfill({ response: res, json: body });
  });
  let calls = 0;
  await page.route(/\/analyst$/, async (route) => {
    calls += 1;
    const sent = route.request().postDataJSON();
    if (calls === 1) {
      expect(sent.history).toEqual([]);
      await route.fulfill({ json: {
        status: "answered", model: "mock", elapsed_ms: 10,
        answer: "Revenue was **1.8M** in Nov 2024 [e1], up 127.0% [c1].\n- Measured as sum of Revenue",
        followups: ["Which region grew most?"],
        evidence: [{ id: "e1", kind: "query", title: "Revenue, Nov 2024", cited: true, truncated: false,
                     spec: { measures: [{ field: "Revenue", agg: "sum" }], filters: [{ field: "Order Date", op: "date_range", value: { from: "2024-11-01", to: "2024-11-30" } }] },
                     fields: [{ key: "m0", field: "Revenue", agg: "sum", kind: "measure" }], rows: [[1802396.09]] }],
        calculations: [{ id: "c1", op: "percent_change", label: "Growth vs Oct", inputs: [793900, 1802396.09], result: 1.27,
                         operands: [{ evidence: "e1", row: 0, column: 0 }, { evidence: "e1", row: 0, column: 0 }], cited: true }],
      } });
    } else {
      expect(sent.history.length).toBe(2);
      await route.fulfill({ json: { status: "unverified", model: "mock", elapsed_ms: 5, answer: "I couldn't produce an answer in which every figure is backed by a query result.",
                                    unverified: ["57"], followups: [], evidence: [], calculations: [] } });
    }
  });
  await page.reload();
  await page.getByLabel("Question").fill("How did revenue do in November?");
  await page.getByRole("button", { name: "Ask" }).click();
  const answer = page.getByTestId("analyst-answer");
  await expect(answer).toContainText("Revenue was 1.8M in Nov 2024");
  await answer.getByRole("button", { name: "e1" }).click();
  await expect(panel.getByText("Order Date 2024-11-01 to 2024-11-30").first()).toBeVisible();
  await answer.getByRole("button", { name: "c1" }).click();
  await expect(panel.getByText("= 127%").first()).toBeVisible();
  await expect(page.getByRole("tab", { name: "AI business analyst" })).toHaveCount(0);
  await page.screenshot({ path: "test-results/analyst.png", fullPage: true });
  await panel.getByRole("button", { name: "Which region grew most?" }).click();
  await expect(panel.getByText("Answer withheld")).toBeVisible();
  await expect(panel.getByText(/Unverified figures: 57/)).toBeVisible();
});
