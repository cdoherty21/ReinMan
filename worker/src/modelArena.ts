/** Both existing learning dispatches, in UTC (matching reinman-learn.yml and scheduledJobsDue). */
export function nextLearningCheck(now: Date): string {
  const midnight = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate());
  const today = midnight + (10 * 60 + 53) * 60_000;
  const daily = today > now.getTime() ? today : today + 86_400_000;
  const daysToMonday = (8 - now.getUTCDay()) % 7;
  let monday = midnight + daysToMonday * 86_400_000 + (9 * 60 + 20) * 60_000;
  if (monday <= now.getTime()) monday += 7 * 86_400_000;
  return new Date(Math.min(daily, monday)).toISOString();
}

export type ArenaTotal = {
  model_version: string; opponent: string; races: number;
  wins: number; top3: number; loss: number;
  opponent_wins: number; opponent_loss: number;
};

export async function modelArena(db: D1Database, cutoff: string | null, now = new Date()) {
  const [table, fresh] = await Promise.all([
    db.prepare("SELECT 1 FROM sqlite_schema WHERE name='model_arena_totals' AND type='table'").first(),
    cutoff ? db.prepare(
      "SELECT COUNT(*) AS races, COUNT(DISTINCT race_date) AS days FROM races " +
      "WHERE race_date > ? AND status='official' AND is_cancelled=0",
    ).bind(cutoff).first<{ races: number; days: number }>() : null,
  ]);
  const records = table ? (await db.prepare("SELECT * FROM model_arena_totals").all<ArenaTotal>()).results : [];
  return {
    next_check: nextLearningCheck(now), as_of: now.toISOString(),
    fresh, cutoff, records, required_races: 50, required_days: 3,
  };
}
