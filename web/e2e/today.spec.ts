import { expect, test } from "@playwright/test";

const baseRace = {
  race_id: "fixture", track_id: "AQU", track_name: "Aqueduct", race_number: 1,
  status: "scheduled", is_cancelled: 0, post_time: null,
  top1: null, top2: null, top3: null, field_size: 4,
};

test("Today keeps unresolved races visible and identifies scratched picks on mobile", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 820 });
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/session") {
      return route.fulfill({ json: { authenticated: true, authRequired: true } });
    }
    if (path === "/api/today") {
      return route.fulfill({ json: { date: "2026-11-29", races: [
        baseRace, {
          ...baseRace, race_id: "result", race_number: 2, status: "official",
          post_time: "2026-11-29T16:00:00Z", top1: "1", top1_name: "Example Runner",
          winner: "2", grade_status: "top1_scratched",
          runners: [
            { program_number: "1", horse_name: "Example Runner", horse_id: "example/one", scratched: 1 },
            { program_number: "2", horse_name: "Winner", horse_id: "example/two", scratched: 0 },
          ],
        },
      ] } });
    }
    return route.fulfill({ status: 404, json: {} });
  });
  await page.goto("/?date=2026-11-29");
  await expect(page.getByRole("heading", { name: "Awaiting updates" })).toBeVisible();
  await expect(page.getByText("Post time pending").filter({ visible: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "The day's racing is complete" })).toHaveCount(0);
  await expect(page.getByText("Top pick scratched").filter({ visible: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Horse 2: Winner, details" })).toBeVisible();
  await page.getByRole("button", { name: "Horse 1: Example Runner, scratched, details" }).click();
  await expect(page.getByRole("link", { name: /Example Runner/ })).toHaveAttribute("href", "/stables/example%2Fone");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});
