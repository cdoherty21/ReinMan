import { useState } from "react";
import { api, money, signedPct, stamp } from "../lib";

type Metrics = {
  bets: number; wins: number; losses: number; voids: number; passes: number; unpriced: number;
  returned: number; staked: number; net: number; roi: number | null; paired: number; matched_delta: number | null;
};
type Strategy = Metrics & {
  id: string; name: string; rule: string; days: number; tested_bets: number; tested_days: number;
  qualified: boolean; roi_lower: number | null; delta_lower: number | null; breakdowns: (Metrics & {group: string})[];
};
type Decision = { program: string | null; odds?: number; reason: string };
type Settlement = {status: string; return: number | null; reason?: string};
type Race = {
  race_id: string; track_id: string; race_date: string; quote_at: string; captured_at: string; champion: string;
  choices: Record<string, Decision>; settlement: Record<string, Settlement> | null;
};
type Cursor = { at: string; id: string };
export type PaperArenaData = {
  ready: boolean; pending: number; recent: Race[]; next_cursor?: Cursor | null;
  summary: null | { campaign: string; computed_at: string; start: string | null; settled_races: number;
    records: Strategy[]; leader: string | null; minimum_bets: number; minimum_days: number;
    checkpoint: string | null; next_checkpoint: string | null };
};

// Initial labels are stable v1 identifiers. Results only come from the server.
const INITIAL = [
  ["favorite", "Market favorite"], ["king_value", "King value"], ["fundamental", "Fundamental value"],
  ["conservative", "Market-shrunk value"], ["speed", "Speed figures"], ["pace", "Pace fit"],
  ["connections", "Trainer + jockey"], ["course", "Track / surface fit"], ["form", "Recent form"],
  ["shortener", "Tote shortener"],
];
const blank = (id: string, name: string): Strategy => ({
  id, name, rule:"", bets:0,wins:0,losses:0,voids:0,passes:0,unpriced:0,returned:0,staked:0,net:0,
  roi:null,paired:0,matched_delta:null,days:0,tested_bets:0,tested_days:0,qualified:false,
  roi_lower:null,delta_lower:null,breakdowns:[],
});

export function PaperStrategyArena({ data, reload }: { data?: PaperArenaData; reload: () => void }) {
  const [selected, setSelected] = useState("king_value");
  const [dimension, setDimension] = useState("Track");
  const [older, setOlder] = useState<{rows:Race[]; cursor:Cursor|null} | null>(null);
  const [busy, setBusy] = useState(false);
  const [historyError,setHistoryError] = useState("");
  const cursor = older ? older.cursor : data?.next_cursor;
  const recent = [...(data?.recent ?? []), ...(older?.rows ?? [])].filter((r,i,list)=>list.findIndex(x=>x.race_id===r.race_id)===i);
  async function loadOlder() {
    if (!cursor || busy) return;
    setBusy(true);setHistoryError("");
    try {
      const params = new URLSearchParams({at:cursor.at,id:cursor.id});
      const result = await api<{recent:Race[];next_cursor:Cursor|null}>(`/api/paper-strategy/history?${params}`);
      setOlder(prev=>({rows:[...(prev?.rows??[]),...result.recent],cursor:result.next_cursor}));
    } catch (e) {setHistoryError(String(e));} finally {setBusy(false);}
  }
  const summary = data?.summary;
  const records = summary?.records ?? INITIAL.map(([id,name]) => blank(id,name));
  const selectedRecord = records.find(r=>r.id===selected);
  const leader = records.find(r=>r.id===summary?.leader && r.qualified);
  const groups = selectedRecord?.breakdowns.filter(g=>g.group.startsWith(dimension+": ")) ?? [];
  return <section className="card model-arena" id="paper-arena" aria-labelledby="paper-title">
    <h2 id="paper-title">Profitability competition</h2>
    <div className="arena-king">
      <div><span className="small">Paper strategies · not real bets</span>
        <h3>{leader ? "♛ Research candidate: "+leader.name : "No proven profitable strategy yet"}</h3>
        <span className="small muted">The official model remains separate. No automatic wagering or model promotion.</span>
      </div><button className="btn" type="button" onClick={()=>{setOlder(null);reload();}}>Refresh</button>
    </div>
    <p className="small muted">{data?.ready === false ? "Waiting for the paper ledger migration." :
      !summary?.start ? (data?.pending ? `${data.pending} captured races awaiting results; summary pending.` :
      "Awaiting the first eligible live-odds race.") :
      `${summary.settled_races} settled races · ${data?.pending ?? 0} awaiting official results · Updated ${stamp(summary.computed_at)}.`}
      {" "}Ten fixed rules, one hypothetical $2 win wager or pass, on the same captured fields.
      Morning-line-only, stale, ambiguous-interest and missing odds races are excluded.</p>
    <p className="small muted">Review checkpoint: {summary?.next_checkpoint ?? "60 days after the first capture, plus settlement time"}.
      Eligibility requires {summary?.minimum_bets ?? 500} settled and matched bets, {summary?.minimum_days ?? 30} active dates,
      complete priced results, ≥95% matched coverage and conservative positive confidence bounds for ROI and performance versus the market favorite.
      A positive ROI alone is not proof of an edge.</p>
    <div className="table-wrap"><table className="data compact">
      <thead><tr><th>Strategy</th><th className="num">W–L</th><th className="num">Settled bets</th><th className="num">Net</th><th className="num">ROI</th><th className="num">vs market*</th><th>Evidence</th></tr></thead>
      <tbody>{records.map(r=><tr key={r.id}>
        <td><strong>{r.name}</strong>{r.rule && <><br/><span className="small muted">{r.rule}</span></>}</td>
        <td className="num">{r.wins}–{r.losses}</td><td className="num">{r.bets}</td>
        <td className={`num ${r.net>=0?"pos":"neg"}`}>{r.bets ? money(r.net) : "—"}</td>
        <td className={`num ${(r.roi??0)>=0?"pos":"neg"}`}>{signedPct(r.roi)}</td>
        <td className="num">{r.id==="favorite"?"Benchmark":signedPct(r.matched_delta)}</td>
        <td>{r.qualified?"Qualified for further review":r.id==="favorite"?"Comparator":"Collecting evidence"}
          <br/><span className="small muted">{r.days} days · {r.passes} passes · {r.voids} void · {r.unpriced} unpriced</span>
        </td>
      </tr>)}</tbody>
    </table></div>
    <p className="small muted">* Difference in net return per dollar wagered on matched, priced races only.
      Refunds and unpriced outcomes do not count toward ROI; incomplete records prevent promotion.
      Results use official payouts, not the earlier displayed odds. The current-king rules always use the model active at capture.</p>
    <details><summary>Explore strategy breakdowns and individual paper bets</summary>
      <div className="paper-filters">
        <label>Strategy <select aria-label="Paper strategy" value={selected} onChange={e=>setSelected(e.target.value)}>
          {records.map(r=><option key={r.id} value={r.id}>{r.name}</option>)}
        </select></label>
        <label>Breakdown <select aria-label="Paper breakdown" value={dimension} onChange={e=>setDimension(e.target.value)}>
          {["Track","Surface","Distance","Odds"].map(d=><option key={d}>{d}</option>)}
        </select></label>
      </div>
      {selectedRecord && <p className="small muted">Checkpoint sample: {selectedRecord.tested_bets} bets / {selectedRecord.tested_days} dates.
        {" "}ROI lower bound: {signedPct(selectedRecord.roi_lower)} · matched improvement lower bound: {signedPct(selectedRecord.delta_lower)}.
        Bounds appear only after eligibility requirements are met.</p>}
      {groups.length ? <div className="table-wrap"><table className="data compact">
        <thead><tr><th>{dimension}</th><th className="num">Bets</th><th className="num">W–L</th><th className="num">Net</th><th className="num">ROI</th></tr></thead>
        <tbody>{groups.map(g=><tr key={g.group}><td>{g.group.slice(dimension.length+2)}</td><td className="num">{g.bets}</td>
          <td className="num">{g.wins}–{g.losses}</td><td className="num">{g.bets?money(g.net):"—"}</td><td className="num">{signedPct(g.roi)}</td></tr>)}</tbody>
      </table></div>:<p className="small muted">No settled results for this breakdown yet.</p>}
      <h3>Captured paper opportunities</h3>
      {recent.length ? <div className="table-wrap"><table className="data compact">
        <thead><tr><th>Race</th><th>Paper decision</th><th>Pre-post odds</th><th>Result</th><th>Return</th></tr></thead>
        <tbody>{recent.map(r=>{
          const choice=r.choices[selected], result=r.settlement?.[selected];
          return <tr key={r.race_id}><td>{r.race_id}<br/><span className="small muted">{stamp(r.quote_at)} · {r.champion}</span></td>
            <td>{choice?.program ? "#"+choice.program : "Pass"}<br/><span className="small muted">{choice?.reason}</span></td>
            <td>{choice?.odds!=null?`${choice.odds.toFixed(2)}-1`:"—"}</td>
            <td>{result?.status??"Pending"}{result?.reason&&<><br/><span className="small muted">{result.reason}</span></>}</td>
            <td>{result?.return!=null?money(result.return):"—"}</td></tr>;
        })}</tbody>
      </table></div>:<p className="small muted">No paper opportunities recorded yet.</p>}
      {cursor&&<button type="button" className="btn" disabled={busy} onClick={loadOlder}>{busy?"Loading…":"Load older paper bets"}</button>}
      {historyError&&<p role="alert" className="small neg">{historyError}</p>}
    </details>
  </section>;
}
