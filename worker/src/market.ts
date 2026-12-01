type Quote = { captured_at: string; program_number: string; live_odds: number };
type Field = { program_number: string; horse_name: string };

export async function recordedMarket(db: D1Database, raceId: string, predictionId: number) {
  const rows = await db.prepare(`
    WITH field AS (
      SELECT pr.program_number, pr.horse_name, r.post_time, p.created_at
      FROM predictions p JOIN races r ON r.race_id=p.race_id
      JOIN prediction_runners pr ON pr.prediction_id=p.prediction_id
      JOIN runners u ON u.race_id=r.race_id AND u.program_number=pr.program_number AND u.horse_name=pr.horse_name
      WHERE p.race_id=? AND p.prediction_id=?
    ), quotes AS (
      SELECT strftime('%Y-%m-%dT%H:%M:%fZ', s.captured_at) AS captured_at,
             s.program_number, s.live_odds, f.horse_name
      FROM odds_snapshots s JOIN field f ON f.program_number=s.program_number
      WHERE s.race_id=? AND julianday(s.captured_at)<=julianday(f.created_at)
        AND julianday(s.captured_at)<julianday(f.post_time)
        AND s.live_odds>=0 AND s.live_odds<=1e308
    ), complete AS (
      SELECT MIN(captured_at) AS opening_at, MAX(captured_at) AS latest_at FROM (
        SELECT captured_at FROM quotes GROUP BY captured_at
        HAVING COUNT(*)=COUNT(DISTINCT program_number)
          AND COUNT(*)=(SELECT COUNT(*) FROM prediction_runners WHERE prediction_id=?)
      )
    )
    SELECT q.* FROM quotes q CROSS JOIN complete c
    WHERE q.captured_at IN (c.opening_at, c.latest_at)
    ORDER BY q.captured_at, q.program_number
  `).bind(raceId, predictionId, raceId, predictionId).all<Quote & Field>();

  const quotes = rows.results ?? [];
  if (!quotes.length) return null;
  const openingAt = quotes[0].captured_at;
  const latestAt = quotes[quotes.length - 1].captured_at;
  const opening = quotes.filter((quote) => quote.captured_at === openingAt);
  const latest = new Map(quotes.filter((quote) => quote.captured_at === latestAt)
    .map((quote) => [quote.program_number, quote.live_odds]));
  const sum = (prices: Iterable<number>) => Array.from(prices).reduce((s, price) => s + 1 / (price + 1), 0);
  const openingTotal = sum(opening.map((quote) => quote.live_odds));
  const latestTotal = sum(latest.values());

  return {
    opening_at: openingAt, latest_at: latestAt,
    runners: opening.map((quote) => {
      const latestOdds = latest.get(quote.program_number)!;
      return {
        program_number: quote.program_number, horse_name: quote.horse_name,
        opening_odds: quote.live_odds, latest_odds: latestOdds,
        opening_probability: (1 / (quote.live_odds + 1)) / openingTotal,
        latest_probability: (1 / (latestOdds + 1)) / latestTotal,
      };
    }),
  };
}
