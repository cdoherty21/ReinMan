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

test("the live leaderboard crowns the official model and counts down to the next check", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 820 });
  const now = new Date("2026-12-04T10:51:30Z");
  await page.clock.install({ time: now });
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/session") return route.fulfill({ json: { authenticated: true, authRequired: true } });
    if (path === "/api/performance") return route.fulfill({ json: { computed_at: null, stats: null, tracks: [] } });
    if (path === "/api/status") return route.fulfill({ json: { counts: {}, jobs: [], champion: null } });
    if (path === "/api/models") return route.fulfill({ json: {
      models: [
        { model_version: "shadow-v1", kind: "ensemble", status: "rejected", metrics: { learning_stage: "regularized_logit" } },
        { model_version: "market-v0", kind: "market_baseline", status: "champion" },
      ],
      events: [], backtests: [],
      arena: { next_check: "2026-12-04T10:53:00Z", cutoff: "2026-12-01", fresh: { races: 47, days: 2 },
        required_races: 50, required_days: 3, records: [
          { model_version: "market-v0", opponent: "", races: 12, wins: 4, top3: 8, loss: 24 },
          { model_version: "shadow-v1", opponent: "market-v0", races: 12, wins: 5, top3: 8, loss: 22,
            opponent_wins: 4, opponent_loss: 24 },
        ] },
    } });
    return route.fulfill({ status: 404, json: {} });
  });
  await page.goto("/performance");
  const board = page.getByRole("region", { name: "Live Model Leaderboard" });
  await expect(board.getByText(/Current champion/)).toBeVisible();
  await expect(board.getByRole("heading", { name: "Morning-line market baseline" })).toBeVisible();
  await expect(board.getByRole("row", { name: /Regularized logit/ })).toContainText("5–7");
  await expect(board.getByRole("row", { name: /Regularized logit/ })).toContainText("41.7% / 33.3%");
  await expect(board.getByText(/47 official races across 2 new race dates/)).toBeVisible();
  await expect(board.getByRole("timer")).toContainText("1m");
  await page.clock.fastForward(91_000);
  await expect(board.getByRole("timer")).toHaveText("Scheduled check due");
});

test("profitability competition shows ten paper strategies before results and opens the audit ledger on mobile", async ({page})=>{
  await page.setViewportSize({width:390,height:820});
  await page.route("**/api/**", async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==="/api/session")return route.fulfill({json:{authenticated:true,authRequired:true}});
    if(path==="/api/performance")return route.fulfill({json:{computed_at:null,stats:null,tracks:[]}});
    if(path==="/api/status")return route.fulfill({json:{counts:{},jobs:[],champion:null}});
    if(path==="/api/models")return route.fulfill({json:{models:[],events:[{id:1,at:"2026-12-27T19:00:00Z",event:"promotion_deferred",model_version:"shadow",details:{promotion_reason:"accuracy passed; prospective profitability evidence and review required"}}],backtests:[],paper:{ready:true,summary:null,pending:0,recent:[]}}});
    return route.fulfill({status:404,json:{}});
  });
  await page.goto("/performance");
  const arena=page.getByRole("region",{name:"Profitability competition"});
  await expect(arena.getByRole("heading",{name:"No proven profitable strategy yet"})).toBeVisible();
  await expect(arena.getByRole("row")).toHaveCount(11);
  await expect(page.getByText(/Accuracy qualified; awaiting prospective profitability evidence/)).toBeVisible();
  await expect(arena.getByRole("row", { name: /Speed figures/ })).toBeVisible();
  await arena.getByText("Explore strategy breakdowns and individual paper bets").click();
  await arena.getByRole("combobox",{name:"Paper strategy"}).selectOption("speed");
  await expect(arena.getByText("No paper opportunities recorded yet.")).toBeVisible();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth+1)).toBeTruthy();
});
