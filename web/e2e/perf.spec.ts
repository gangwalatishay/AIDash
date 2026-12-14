/**
 * Browser performance measurement (opt-in: PERF_FILE=/path/to.csv npx playwright test perf).
 * Measures, in a real Chromium against the running stack:
 *   - dashboard time-to-interactive: navigation start -> every widget rendered with data (NFR-PERF-02);
 *     the first open (server result cache cold) is reported separately from repeated opens (cache warm)
 *   - filter apply latency: selecting a filter value -> every affected widget re-rendered (NFR-PERF-03)
 * Results are printed as JSON and written to PERF_OUT if set. Nothing is asserted against targets here:
 * the numbers are evidence for docs/PRODUCTION_READINESS_REPORT.md, compared there.
 */
import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const FILE = process.env.PERF_FILE;
const RUNS = Number(process.env.PERF_RUNS ?? 20);
test.skip(!FILE, "set PERF_FILE to run the browser performance measurement");
test.setTimeout(600_000);

const pct = (xs: number[], p: number) => [...xs].sort((a, b) => a - b)[Math.min(xs.length - 1, Math.round((p / 100) * (xs.length - 1)))];
const stats = (xs: number[]) => ({ n: xs.length, p50_ms: Math.round(pct(xs, 50)), p95_ms: Math.round(pct(xs, 95)), max_ms: Math.round(Math.max(...xs)) });

test("dashboard TTI and filter latency", async ({ page }) => {
  const email = `perf-${Date.now()}@example.com`;
  const api = async (method: string, url: string, data?: unknown, multipart?: Record<string, unknown>) => {
    const csrf = (await page.context().cookies()).find((c) => c.name === "aidash_csrf")?.value ?? "";
    const r = await page.request.fetch(url, { method, data: data as never, multipart: multipart as never, headers: { "X-CSRF-Token": csrf } });
    expect(r.ok(), `${method} ${url}: ${await r.text()}`).toBeTruthy();
    return r.json();
  };
  await page.goto("/");
  await api("POST", "/api/auth/register", { email, password: "Perf-pass-123456", name: "Perf" });
  const org = (await api("POST", "/api/orgs", { name: "Perf" })).organization.id as string;
  const ws = (await api("GET", `/api/orgs/${org}/workspaces`)).workspaces[0].id as string;
  const up = (await api("POST", `/api/orgs/${org}/uploads`, undefined, {
    files: { name: path.basename(FILE!), mimeType: "text/csv", buffer: fs.readFileSync(FILE!) },
    workspace_id: ws,
  })).results[0].upload;
  await expect.poll(async () => (await api("GET", `/api/orgs/${org}/uploads/${up.id}`)).upload.status, { timeout: 60_000 }).not.toMatch(/^(inspecting|pending)$/);
  const v = (await api("POST", `/api/orgs/${org}/uploads/${up.id}/ingest`, { sheets: [], mode: "new", dataset_name: "Perf" })).versions[0];
  await expect.poll(async () => (await api("GET", `/api/orgs/${org}/datasets/${v.dataset_id}/versions/${v.id}`)).version.status, { timeout: 120_000 }).toBe("ready");
  const dash = (await api("GET", `/api/orgs/${org}/dashboards`)).dashboards.find((d: { dataset_id: string }) => d.dataset_id === v.dataset_id);
  const url = `/app/${org}/dashboards/${dash.id}`;

  const allReady = async () => {
    await page.waitForFunction(() => {
      const cards = [...document.querySelectorAll<HTMLElement>(".widget-card")];
      return cards.length > 0 && cards.every((c) => c.dataset.state === "ready");
    }, undefined, { timeout: 30_000, polling: "raf" });
    return page.evaluate(() => new Promise<number>((res) => requestAnimationFrame(() => res(performance.now()))));
  };

  // first open of a freshly ingested dataset: every widget query misses the server result cache
  await page.goto(url);
  const firstOpen = await allReady();
  const widgets = await page.locator(".widget-card").count();

  const tti: number[] = [];
  for (let i = 0; i < RUNS; i++) {
    // fresh page (empty client query cache, JS re-executed); the server-side result cache is warm from earlier opens
    await page.goto("about:blank");
    await page.goto(url);
    const end = await allReady();
    tti.push(end); // performance.now() is relative to navigation start
  }

  // filter latency: pick values in the first filter control and time until all widgets re-render
  const filterTimes: number[] = [];
  let skipped = 0;
  const trigger = page.getByRole("button", { name: /^(Region|Category|Channel|Country)/ }).first();
  for (let i = 0; i < Math.min(RUNS, 12); i++) {
    await trigger.click();
    const opts = page.getByRole("dialog").getByRole("checkbox");
    await expect(opts.first()).toBeVisible();
    const n = await opts.count();
    // arm an observer BEFORE the click so a fast re-query (loading -> ready within one frame) is still seen
    await page.evaluate(() => {
      const w = window as unknown as { __saw: boolean; __obs?: MutationObserver };
      w.__saw = false;
      w.__obs?.disconnect();
      w.__obs = new MutationObserver((ms) => {
        if (ms.some((m) => (m.target as HTMLElement).dataset?.state === "loading")) w.__saw = true;
      });
      w.__obs.observe(document.body, { subtree: true, attributes: true, attributeFilter: ["data-state"] });
    });
    const t0 = await page.evaluate(() => performance.now());
    await opts.nth(i % n).click();
    const requeried = await page
      .waitForFunction(() => (window as unknown as { __saw: boolean }).__saw, undefined, { timeout: 2_000, polling: "raf" })
      .then(() => true, () => false);
    const t1 = await allReady();
    await page.keyboard.press("Escape");
    if (requeried) filterTimes.push(t1 - t0);
    else skipped++; // answered from the client cache: no network, not a re-query sample
  }

  const out = { file: path.basename(FILE!), widgets, runs: RUNS, first_open_uncached_ms: Math.round(firstOpen), dashboard_tti_server_cache_warm: stats(tti), filter_apply_rerender: stats(filterTimes), filter_samples_served_from_client_cache: skipped };
  console.log(JSON.stringify(out, null, 2));
  if (process.env.PERF_OUT) fs.writeFileSync(process.env.PERF_OUT, JSON.stringify(out, null, 2));
});
