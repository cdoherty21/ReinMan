import { expect, test } from "@playwright/test";

for (const width of [390, 1280]) {
  test(`Performance shows the latest training evaluation at ${width}px`, async ({ page }) => {
    const waitingForFreshRaces = width === 390;
    await page.setViewportSize({ width, height: 820 });
    await page.route("**/api/**", async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/api/session") {
        return route.fulfill({ json: { authenticated: true, authRequired: true } });
      }
      if (path === "/api/performance") {
        return route.fulfill({ json: { computed_at: null, stats: null, tracks: [] } });
      }
      if (path === "/api/models") {
        return route.fulfill({
          json: {
            models: [], backtests: [],
            events: [{
              id: 1, at: "2026-11-29T12:00:00Z", model_version: null, event: "training_skipped",
              details: {
                race_days: 10, races: 100, runner_starts: 600,
                ...(waitingForFreshRaces ? {
                  status: "awaiting_fresh_test", fresh_test_races: 24, fresh_test_required: 50,
                } : {}),
              },
            }],
          },
        });
      }
      if (path === "/api/intelligence") return route.fulfill({ json: { leaders: [], headlines: [] } });
      if (path === "/api/actual-wagers") return route.fulfill({ json: { rows: [] } });
      if (path === "/api/status") return route.fulfill({ json: { counts: {}, jobs: [], champion: null } });
      return route.fulfill({ status: 404, json: {} });
    });
    await page.goto("/performance");
    const status = waitingForFreshRaces ? "Waiting for fresh test races" : "Insufficient training or validation data";
    const evaluation = page.getByText(status, { exact: false });
    await expect(evaluation).toContainText("10 usable race days · 100 usable races");
    await expect(evaluation).toContainText("600 runner starts");
    if (waitingForFreshRaces) await expect(evaluation).toContainText("24 of 50 fresh test races");
    await expect(page.getByRole("heading", { name: "Model Learning & Audit" })).toBeVisible();
  });
}

test("select a racetrack by name from the Performance overview", async ({ page }) => {
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/session") {
      return route.fulfill({ json: { authenticated: true, authRequired: true } });
    }
    if (path === "/api/tracks") {
      return route.fulfill({ json: { tracks: [{ track_id: "AQU", name: "Aqueduct" }] } });
    }
    if (path === "/api/performance") {
      return route.fulfill({ json: { computed_at: null, stats: null, tracks: [] } });
    }
    if (path === "/api/models") return route.fulfill({ json: { models: [], events: [], backtests: [] } });
    if (path === "/api/intelligence") return route.fulfill({ json: { leaders: [], headlines: [] } });
    if (path === "/api/actual-wagers") return route.fulfill({ json: { rows: [] } });
    return route.fulfill({ status: 404, json: {} });
  });
  await page.goto("/performance");
  const track = page.getByRole("combobox", { name: "Racetrack" });
  await track.fill("aque");
  await expect(page.getByRole("option", { name: /Aqueduct/ })).toBeVisible();
  const selected = page.waitForRequest(request => request.url().includes("/api/performance?track=AQU"));
  await track.press("Enter");
  await selected;
  await expect(track).toHaveValue("Aqueduct");
  await page.getByRole("button", { name: "All racetracks" }).click();
  await expect(track).toHaveValue("");
});

test("inspect chart dates and calibration groups with the keyboard", async ({ page }) => {
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/session") {
      return route.fulfill({ json: { authenticated: true, authRequired: true } });
    }
    if (path === "/api/performance") {
      return route.fulfill({ json: { computed_at: null, tracks: [], stats: {
        picks: { graded: 2 }, wagers: { wagers: 2, net: 1 },
        pick_breakdowns: {}, wager_breakdowns: {}, selection_ranking: {}, benchmarks: {},
        pl_series: [
          { date: "2026-11-25", wagers_net: -2, top_pick_flat_net: -2 },
          { date: "2026-11-26", wagers_net: 1, top_pick_flat_net: 3 },
        ],
        calibration: [{ predicted: 0.25, actual: 0.5, n: 4 }],
      } } });
    }
    if (path === "/api/models") return route.fulfill({ json: { models: [], events: [], backtests: [] } });
    if (path === "/api/intelligence") return route.fulfill({ json: { leaders: [], headlines: [] } });
    if (path === "/api/actual-wagers") return route.fulfill({ json: { rows: [] } });
    if (path === "/api/tracks") return route.fulfill({ json: { tracks: [] } });
    return route.fulfill({ status: 404, json: {} });
  });
  await page.goto("/performance");
  const profit = page.getByRole("img", { name: /Cumulative profit and loss/ });
  await profit.press("ArrowRight");
  await expect(page.getByRole("status")).toContainText("11/25/2026");
  await profit.press("ArrowRight");
  await expect(page.getByRole("status")).toContainText("11/26/2026");
  await profit.press("Escape");
  await expect(page.getByRole("status")).toHaveCount(0);

  await page.getByRole("img", { name: /Predicted versus actual win rate/ }).press("ArrowRight");
  await expect(page.getByRole("status")).toContainText("4 runners");
});
