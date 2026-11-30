import { expect, test } from "@playwright/test";

for (const width of [390, 1280]) {
  test(`Performance shows the latest training evaluation at ${width}px`, async ({ page }) => {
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
              details: { race_days: 10, races: 100, runner_starts: 600 },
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
    await expect(page.getByText(/Insufficient training or validation data/)).toContainText(
      "10 usable race days · 100 usable races · 600 runner starts",
    );
    await expect(page.getByRole("heading", { name: "Model Learning & Audit" })).toBeVisible();
  });
}
