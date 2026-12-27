import { useEffect, useState } from "react";
import { pct } from "../lib";

type RecordRow = {
  model_version: string; opponent: string; races: number; wins: number;
  top3: number; loss: number; opponent_wins: number; opponent_loss: number;
};
export type Arena = {
  records: RecordRow[]; next_check: string; as_of: string; cutoff: string | null;
  fresh: { races: number; days: number } | null; required_races: number; required_days: number;
};
type ArenaModel = { model_version: string; kind: string; status: string; metrics: Record<string, unknown> | null };

export function countdown(ms: number) {
  if (!(ms > 0)) return "Scheduled check due";
  const minutes = Math.floor(ms / 60_000);
  const seconds = Math.floor(ms / 1000) % 60;
  if (minutes < 1) return `${seconds}s`;
  const hours = Math.floor(minutes / 60);
  return hours ? `${hours}h ${minutes % 60}m` : `${minutes}m ${seconds}s`;
}

function modelName(model: ArenaModel) {
  if (model.kind === "market_baseline") return "Morning-line market baseline";
  if (model.metrics?.learning_stage === "regularized_logit") return "Regularized logit";
  if (model.kind === "ensemble") return "Ensemble";
  return model.kind;
}

export function ModelArena({ models, arena, reload }: { models: ArenaModel[]; arena: Arena; reload: () => void }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const due = Date.parse(arena.next_check);
  useEffect(() => {
    const delay = due - Date.now() + 120_000;
    if (delay < 0 || !Number.isFinite(delay)) return;
    const timer = window.setTimeout(reload, delay);
    return () => window.clearTimeout(timer);
  }, [due, reload]);
  const king = models.find((m) => m.status === "champion");
  const contenders = models.filter((m) => ["candidate", "retired", "rejected"].includes(m.status));
  const kingRecord = arena.records.find((r) => !r.opponent && r.model_version === king?.model_version);
  const lookup = new Map(arena.records.filter((r) => r.opponent === king?.model_version).map((r) => [r.model_version, r]));
  const formerMatchups = arena.records.filter((r) => r.opponent && r.opponent !== king?.model_version);
  const active = new Set(contenders.slice(0, 2).map((m) => m.model_version));
  const ranked = [...contenders].sort((a, b) => {
    const ar = lookup.get(a.model_version), br = lookup.get(b.model_version);
    if (ar && br) return (ar.loss - ar.opponent_loss) / ar.races - (br.loss - br.opponent_loss) / br.races;
    if (ar || br) return ar ? -1 : 1;
    return Number(active.has(b.model_version)) - Number(active.has(a.model_version));
  });
  return (
    <section id="model-arena" className="card model-arena" aria-labelledby="arena-title">
      <h2 id="arena-title">Live Model Leaderboard</h2>
      {king && <div className="arena-king">
        <div><span className="small" aria-label="Current champion">♛ Current champion · Official picks</span>
          <h3>{modelName(king)}</h3><span className="small muted mono">{king.model_version}</span></div>
        <div>{kingRecord ? <><strong>{kingRecord.wins}–{kingRecord.races - kingRecord.wins}</strong>
          <br /><span className="small">{pct(kingRecord.wins / kingRecord.races)} wins · {kingRecord.races} graded</span></>
          : <span className="small muted">No graded head-to-head races yet</span>}</div>
      </div>}
      <div className="arena-countdown">
        <div><strong>Next scheduled challenge check</strong><br />
          <span role="timer">{countdown(due - now)}</span> <span className="small muted">· {new Date(due).toLocaleString()}</span></div>
        <button type="button" className="btn" onClick={reload}>Refresh</button>
      </div>
      <p className="small muted">
        {arena.fresh && <>Since {arena.cutoff}: {arena.fresh.races} official races across {arena.fresh.days} new race dates.{" "}</>}
        The check needs {arena.required_races} eligible fresh races across {arena.required_days} new race dates. A check can defer the matchup if data or D1 headroom is short.
      </p>
      <h3>Challengers</h3>
      {ranked.length === 0 ? <p className="small muted">No trained challengers yet.</p> :
        <div className="table-wrap"><table className="data compact">
          <thead><tr><th>Model</th><th>Live status</th><th className="num">Races</th><th className="num">Wins–losses</th><th className="num">Win %</th><th className="num">Top 3</th><th className="num">Win % vs king*</th><th className="num">Log loss Δ*</th></tr></thead>
          <tbody>{ranked.map((m) => {
            const r = lookup.get(m.model_version);
            const prior = !r && arena.records.some((row) => row.model_version === m.model_version && !!row.opponent);
            const delta = r && (r.loss - r.opponent_loss) / r.races;
            return <tr key={m.model_version}>
              <td>{modelName(m)}<br /><span className="small muted mono">{m.model_version}</span></td>
              <td>{active.has(m.model_version) ? r ? "Recording" : "Awaiting first result" : "Not recording"}{prior && <><br /><span className="small muted">Prior opponent on record</span></>}</td>
              <td className="num">{r?.races ?? 0}</td><td className="num">{r ? `${r.wins}–${r.races - r.wins}` : "—"}</td>
              <td className="num">{r ? pct(r.wins / r.races) : "—"}</td><td className="num">{r ? pct(r.top3 / r.races) : "—"}</td>
              <td className="num">{r ? `${pct(r.wins / r.races)} / ${pct(r.opponent_wins / r.races)}` : "—"}</td>
              <td className="num">{delta == null ? "—" : `${delta > 0 ? "+" : ""}${delta.toFixed(3)}`}</td>
            </tr>;
          })}</tbody>
        </table></div>}
      {formerMatchups.length > 0 && <details>
        <summary>Records against former champions</summary>
        <div className="table-wrap"><table className="data compact">
          <thead><tr><th>Challenger</th><th>Opponent</th><th className="num">Races</th><th className="num">Wins–losses</th><th className="num">Win %</th></tr></thead>
          <tbody>{formerMatchups.map((r) => <tr key={`${r.model_version}:${r.opponent}`}>
            <td>{r.model_version}</td><td>{r.opponent}</td><td className="num">{r.races}</td>
            <td className="num">{r.wins}–{r.races - r.wins}</td><td className="num">{pct(r.wins / r.races)}</td>
          </tr>)}</tbody>
        </table></div>
      </details>}
      <p className="small muted">* Challenger vs. champion on the exact same races and pre-post snapshot. Negative log loss difference favors the challenger. Historical tests and unmatched fields don’t count. Accuracy is diagnostic: automatic accuracy-only promotion is held while prospective profitability is evaluated.</p>
    </section>
  );
}
