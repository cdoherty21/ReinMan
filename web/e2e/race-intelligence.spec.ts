import { expect, test } from "@playwright/test";

test("race analysis shows the saved pace map and requests market reads on demand", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 820 });
  const runners = ["Alpha", "Beta", "Gamma"].map((horse_name, i) => ({
    horse_name, program_number: String(i + 1), rank: i + 1, scratched: 0,
    win_prob: [0.5, 0.3, 0.2][i], fair_odds: [1, 2.33, 4][i], show_prob: 1, factors: [],
  }));
  const scenario = {
    runners: { "1": { win: .5 }, "2": { win: .3 }, "3": { win: .2 } },
    most_frequent_exacta: ["1", "2"], exacta_frequency: .21,
  };
  let marketRequests = 0;
  await page.route("**/api/**", route => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/session") return route.fulfill({ json: { authenticated: true, authRequired: true } });
    if (path === "/api/race/AQU-fixture/market") {
      marketRequests++;
      return route.fulfill({ json: { market: {
        opening_at: "2026-11-29T15:00:00Z", latest_at: "2026-11-29T15:50:00Z",
        runners: [{ program_number: "1", horse_name: "Alpha", opening_odds: 3, latest_odds: 2,
          opening_probability: .2, latest_probability: .32 }],
      } } });
    }
    if (path === "/api/race/AQU-fixture") return route.fulfill({ json: {
      race: { race_date: "2026-11-29", track_id: "AQU", race_number: 1, post_time: "2026-11-29T16:00:00Z" },
      lock: null, snapshots: [], picks: runners, runners, wagers: [], results: [], payoffs: [], changes: [],
      prediction: {
        prediction_id: 7, model_version: "fixture", top1: "1", top2: "2", top3: "3", most_likely: "1",
        confidence: "Low", confidence_score: .1, decision: "pass", take: "Fixture analysis.",
        data_notes: { unavailable: [], odds_basis: "morning_line" },
        pace: { scenario: "Honest", early_speed_count: 2, simulation: {
          simulations: 4096, field_size: 3,
          runners: runners.map((runner, i) => ({ program_number: runner.program_number, calls: i + 1, early_position: (i + 1) / 4 })),
          scenarios: { slow: scenario, hot: scenario },
        } },
      },
    } });
    return route.fulfill({ status: 404, json: {} });
  });
  await page.goto("/race/AQU-fixture");
  const pace = page.getByRole("region", { name: "Projected Pace Map" });
  await expect(pace.getByRole("list").getByText("Alpha")).toBeVisible();
  expect(marketRequests).toBe(0);
  await pace.getByText("Slow and hot pace scenarios").focus();
  await page.keyboard.press("Enter");
  await expect(pace.getByRole("columnheader", { name: "Hot pace" })).toBeVisible();
  await page.getByText("Recorded Market Movement").click();
  await expect(page.getByText("12.0 pp")).toBeVisible();
  expect(marketRequests).toBe(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});
