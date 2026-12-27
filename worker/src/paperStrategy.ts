// Only derived aggregates and bounded, indexed pages of the audit ledger are read.
// No entire-corpus scans and no wager placement functionality.
type PaperRace = {
  race_id: string; race_date: string; track_id: string; surface: string | null;
  distance_yards: number | null; captured_at: string; quote_at: string;
  post_time: string; champion: string; choices: string; settled_at: string | null; settlement: string | null;
};
type Cursor = { at: string; id: string };

export async function paperHistory(db: D1Database, cursor?: Cursor) {
  const query = "SELECT race_id,race_date,track_id,surface,distance_yards,captured_at,quote_at,post_time,champion,choices,settled_at,settlement " +
    "FROM paper_strategy_races " + (cursor ? "WHERE (captured_at,race_id) < (?,?) " : "") +
    "ORDER BY captured_at DESC,race_id DESC LIMIT 21";
  const statement = db.prepare(query);
  const rows = (await (cursor ? statement.bind(cursor.at,cursor.id) : statement).all<PaperRace>()).results;
  const hasMore = rows.length > 20;
  const page = rows.slice(0,20);
  const last = page.at(-1);
  return { recent: page.map((r) => ({...r, choices: JSON.parse(r.choices),
      settlement: r.settlement ? JSON.parse(r.settlement) : null})),
    next_cursor: hasMore && last ? {at:last.captured_at,id:last.race_id} : null };
}

export async function paperStrategyArena(db: D1Database) {
  const table = await db.prepare(
    "SELECT 1 FROM sqlite_schema WHERE name='paper_strategy_races' AND type='table'",
  ).first();
  if (!table) return { ready: false, summary: null, recent: [], next_cursor:null, pending: 0 };
  const [summary, recent, pending] = await Promise.all([
    db.prepare("SELECT json,computed_at FROM stats_cache WHERE key='paper_strategies_v1'")
      .first<{json: string; computed_at: string}>(),
    paperHistory(db),
    db.prepare("SELECT COUNT(*) AS n FROM paper_strategy_races WHERE settled_at IS NULL").first<{n: number}>(),
  ]);
  return {ready: true, summary: summary ? JSON.parse(summary.json) : null, pending: pending?.n ?? 0, ...recent};
}
