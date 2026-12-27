/// <reference types="node" />
import { DatabaseSync } from "node:sqlite";
import { readdirSync, readFileSync } from "node:fs";
import { expect, test } from "vitest";
import { paperHistory, paperStrategyArena } from "./paperStrategy";

function database() {
  const sqlite = new DatabaseSync(":memory:");
  for (const name of readdirSync("worker/migrations").sort()) sqlite.exec(readFileSync("worker/migrations/"+name,"utf8"));
  const db = {prepare(sql:string) {
    let args: (string|number|null)[]=[];
    return {bind(...params:(string|number|null)[]) {args=params;return this;},
      async first() {return sqlite.prepare(sql).get(...args) ?? null;},
      async all() {return {results:sqlite.prepare(sql).all(...args)};},
    };
  }} as unknown as D1Database;
  return {sqlite,db};
}

test("empty paper ledger exposes no fabricated results; paginates immutable records by timestamp and id",async()=>{
  const {sqlite,db}=database();
  expect(await paperStrategyArena(db)).toMatchObject({ready:true,summary:null,recent:[],pending:0});
  // Equal capture times deliberately test the secondary race id cursor.
  for(let i=0;i<23;i++){
    const id="R"+String(i).padStart(2,"0");
    sqlite.prepare("INSERT INTO races(race_id,track_id,race_date,race_number,post_time,source) VALUES (?,'AQU','2099-01-01',?,'2099-01-01T12:00:00Z','test')").run(id,i);
    sqlite.prepare("INSERT INTO paper_strategy_races(race_id,campaign,race_date,track_id,captured_at,quote_at,post_time,champion,choices) VALUES (?,'paper-v1','2099-01-01','AQU','2099-01-01T11:50:00Z','2099-01-01T11:49:00Z','2099-01-01T12:00:00Z','king',?)")
      .run(id,JSON.stringify({favorite:{program:"1",odds:2}}));
  }
  const data=await paperStrategyArena(db);
  expect(data.pending).toBe(23);
  expect(data.recent.length).toBe(20);
  expect(data.recent[0].choices.favorite.program).toBe("1");
  expect(data.next_cursor).not.toBeNull();
  const after=await paperHistory(db,data.next_cursor!);
  expect(after.recent.length).toBe(3);
  expect(new Set([...data.recent,...after.recent].map(r=>r.race_id)).size).toBe(23);
  expect(after.next_cursor).toBeNull();
});
