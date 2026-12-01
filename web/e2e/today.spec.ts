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
  await expect(page.getByTitle("Rein Man's top pick was scratched").filter({ visible: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Horse 2: Winner, details" })).toBeVisible();
  await page.getByRole("button", { name: "Horse 1: Example Runner, scratched, details" }).click();
  await expect(page.getByRole("link", { name: /Example Runner/ })).toHaveAttribute("href", "/stables/example%2Fone");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

for (const width of [1280, 1060]) test(`desktop results keep the status pill, winner number and confidence on one line (${width}px)`, async ({ page }) => {
  await page.setViewportSize({ width, height: 900 });
  const runners = ["1", "2", "3", "4", "5", "8"].map(n => ({ program_number: n, horse_name: `Runner ${n}`, horse_id: `r/${n}`, scratched: n === "3" ? 1 : 0 }));
  const done = { ...baseRace, status: "official", post_time: "2026-11-29T16:00:00Z", confidence: "Medium", runners };
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/session") return route.fulfill({ json: { authenticated: true, authRequired: true } });
    if (path === "/api/today") return route.fulfill({ json: { date: "2026-11-29", races: [
      { ...done, race_id: "a", race_number: 1, top1: "2", top1_name: "Runner 2", winner: "5", top1_finish: 2, confidence: "Low" },
      { ...done, race_id: "b", race_number: 2, top1: "3", top1_name: "Little Cay", winner: "8", grade_status: "top1_scratched" },
      { ...done, race_id: "c", race_number: 3, top1: "4", top1_name: "Runner 4", winner: "1", top1_finish: null },
    ] } });
    return route.fulfill({ status: 404, json: {} });
  });
  await page.goto("/?date=2026-11-29");
  const table = page.locator(".race-table-desktop");
  await expect(table.getByTitle("Rein Man's top pick was scratched")).toBeVisible();
  for (const line of await table.locator(".result-line").all()) {
    const box = await line.boundingBox();
    expect(box!.height).toBeLessThan(40); // one line: pill and winner number side by side
  }
  for (const pill of await table.locator(".conf").all()) expect((await pill.boundingBox())!.height).toBeLessThan(30);
  await page.screenshot({ path: `test-results/today-results-${width}.png`, fullPage: true });
});
