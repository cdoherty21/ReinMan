import { expect, it } from "vitest";
import { d1, migratedSqlite } from "./d1shim";
import worker from "./index";

it("only compares complete tote lines available when the chosen prediction was created", async () => {
  const sqlite = migratedSqlite();
  sqlite.exec(`
    INSERT INTO races(race_id,track_id,race_date,race_number,post_time,source)
    VALUES ('fixture','AQU','2099-11-10',1,'2099-11-10T18:00:00Z','fixture');
    INSERT INTO predictions(prediction_id,race_id,model_version,created_at,reason,top1,most_likely,confidence,confidence_score,decision,take,inputs_hash)
    VALUES (1,'fixture','model','2099-11-10T17:30:00Z','fixture','1','1','Low',0,'pass','fixture','a');
    INSERT INTO runners(race_id,program_number,horse_id,horse_name)
    VALUES ('fixture','1','alpha','Alpha'), ('fixture','2','beta','Beta');
    INSERT INTO prediction_runners(prediction_id,program_number,horse_name,rank,win_prob,place_prob,show_prob,exp_finish,fair_odds)
    VALUES (1,'1','Alpha',1,0.6,1,1,1.4,0.67), (1,'2','Beta',2,0.4,1,1,1.6,1.5);
  `);
  const quote = sqlite.prepare("INSERT INTO odds_snapshots (race_id, program_number, captured_at, live_odds) VALUES ('fixture', ?, ?, ?)");
  for (const [minute, first, second] of [["00", 3, 1], ["10", 9, null], ["20", 1, 3], ["40", 1, 4]] as const) {
    quote.run("1", `2099-11-10T17:${minute}:00Z`, first);
    if (second !== null) quote.run("2", `2099-11-10T17:${minute}:00Z`, second);
  }
  const request = new Request("https://test.invalid/api/race/fixture/market?prediction=1");
  const DB = d1(sqlite);
  const ASSETS = {} as Fetcher;
  expect((await worker.fetch(request, { DB, ASSETS })).status).toBe(401);
  const env = { DB, ASSETS, AUTH_DISABLED: "true" };
  const response = await worker.fetch(request, env);
  expect(response.status).toBe(200);
  const { market } = await response.json() as { market: { opening_at: string; latest_at: string; runners: unknown[] } };
  expect(market.opening_at).toMatch(/17:00/);
  expect(market.latest_at).toMatch(/17:20/);
  expect(market.runners[0]).toMatchObject({ opening_odds: 3, latest_odds: 1,
    opening_probability: 1 / 3, latest_probability: 2 / 3 });
  sqlite.exec("UPDATE runners SET horse_name='Different runner' WHERE program_number='1'");
  expect(await (await worker.fetch(request, env)).json()).toEqual({ market: null });
});
