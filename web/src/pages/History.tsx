import { useEffect, useId, useRef, useState } from "react";
import { Link } from "../main";
import { fmtDate, money, odds, shiftDate, stamp, todayET, useApi, wagerLabel } from "../lib";
import { HorseNumber, HorseSelection, Confidence, Empty, ErrorBox, Loading } from "./common";
import { ordinal } from "./Today";

type Row = {
  race_id: string; race_date: string; track_id: string; race_number: number; top1: string; top1_name: string | null;
  top2: string | null; top3: string | null; confidence: string; decision: string; model_version: string; created_at: string;
  locked_at: string; top1_finish: number | null; winner_rank: number | null; top1_odds: number | null;
  top1_win_payoff: number | null; status: string | null; wagered: number; returned: number; pending_wagers: number; unpriced_wagers?: number;
  wager_count: number; wager_type: string | null; wager_selection: string | null; wager_status: string | null;
};

type Wager = {
  wager_id: number; wager_type: string; selection: string; cost: number;
  grade_status: string | null; payout: number | null;
};

function profit(value: number) {
  return (value > 0 ? "+" : "") + money(value);
}

function profitClass(value: number) {
  return value > 0 ? "pos" : value < 0 ? "neg" : "muted";
}

function TopPickProfit({ row }: { row: Row }) {
  if (row.status === "top1_scratched" || row.status === "no_contest") {
    return <span className="muted">{money(0)} · Refunded</span>;
  }
  if (row.status !== "graded") return <span className="muted">Pending</span>;
  if (row.top1_finish === 1 && (row.top1_win_payoff == null || row.top1_win_payoff <= 0)) {
    return <span className="muted">Awaiting payout</span>;
  }
  const net = row.top1_finish === 1 ? row.top1_win_payoff! - 2 : -2;
  return <span className={profitClass(net)}>{profit(net)}</span>;
}

function WagerBreakdown({ row, onClose, dimension = "", value = "", scope = "" }: { row: Row; onClose: () => void; dimension?: string; value?: string; scope?: string }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const { data: raw, error } = useApi<{ wagers: Wager[]; picks?: {program_number:string;odds_used:number|null}[] }>(`/api/race/${encodeURIComponent(row.race_id)}`);
  const band = (o: number | null | undefined) => o == null ? "no odds" : o <= 1 ? "odds-on" : o <= 2.5 ? "1-1 to 5-2" : o <= 5 ? "5-2 to 5-1" : o <= 10 ? "5-1 to 10-1" : o <= 20 ? "10-1 to 20-1" : "20-1+";
  const data = raw && { wagers: raw.wagers.filter(w => scope !== "wagers" || !dimension || (w.grade_status != null && (dimension === "wager_type" ? w.wager_type === value : dimension === "odds_range" ? (w.wager_type === "WIN" ? band(raw.picks?.find(p=>p.program_number===w.selection)?.odds_used) : "n/a (exotic)") === value : true))) };
  useEffect(() => { dialog.current?.showModal(); }, []);
  return (
    <dialog ref={dialog} className="wager-dialog card" onClose={onClose} aria-labelledby="wager-breakdown-title">
      <div className="card-head">
        <h2 id="wager-breakdown-title">{row.track_id} R{row.race_number} · Wager breakdown</h2>
        <button className="btn ghost small" onClick={() => dialog.current?.close()}>Close</button>
      </div>
      <p className="muted small">{fmtDate(row.race_date)} · Rein Man's hypothetical wagers</p>
      {error && <ErrorBox error={error} />}
      {!data && !error && <Loading />}
      {data && (
        <>
          {data.wagers.length === 0 ? <Empty>No recommended wagers.</Empty> : (
            <div className="table-wrap">
              <table className="data compact">
                <thead><tr><th>Bet</th><th>Selection</th><th>Result</th><th className="num">Stake</th><th className="num">Payout</th><th className="num">Net</th></tr></thead>
                <tbody>
                  {data.wagers.map((w) => {
                    const payout = w.grade_status === "unpriced" ? null : w.payout;
                    const net = payout == null ? null : payout - w.cost;
                    return (
                      <tr key={w.wager_id}>
                        <td>{wagerLabel(w.wager_type)}</td>
                        <td className="mono"><HorseSelection selection={w.selection} /></td>
                        <td><span className={`res ${w.grade_status ?? ""}`}>{w.grade_status?.replace(/_/g, " ") ?? "Pending"}</span></td>
                        <td className="num">{money(w.cost)}</td>
                        <td className="num">{money(payout)}</td>
                        <td className={`num ${net == null ? "muted" : profitClass(net)}`}>{net == null ? "—" : profit(net)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
          <p><b>Recommended Bets P/L </b>{data.wagers.some(w => w.grade_status === "unpriced")
            ? <span className="muted">Payoff unavailable</span>
            : data.wagers.some((w) => w.payout == null) ? <span className="muted">Pending settlement</span> : (() => {
            const net = data.wagers.reduce((sum, w) => sum + (w.payout ?? 0) - w.cost, 0);
            return <b className={profitClass(net)}>{profit(net)}</b>;
          })()}</p>
        </>
      )}
    </dialog>
  );
}

type TrackOption = { track_id: string; name: string | null };
export function TrackSearch({ tracks, selected, onSelect }: { tracks: TrackOption[]; selected: string; onSelect: (id: string) => void }) {
  const id = useId();
  const display = (t: TrackOption) => t.name || t.track_id;
  const chosen = tracks.find(t => t.track_id === selected);
  const [draft, setDraft] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const normalize = (s: string) => s.toLowerCase().replace(/[^a-z0-9]/g, "");
  const q = normalize(draft);
  const score = (t: TrackOption) => {
    const n = normalize(display(t)), code = normalize(t.track_id);
    if (!q) return 0;
    if (n === q || code === q) return 0;
    if (n.startsWith(q)) return 1;
    if (code.startsWith(q)) return 2;
    if (n.includes(q)) return 3;
    if (code.includes(q)) return 4;
    return 99;
  };
  const options = tracks.filter(t => score(t) < 99).sort((a,b) => score(a)-score(b) || display(a).localeCompare(display(b))).slice(0,10);
  const choose = (t: TrackOption) => { onSelect(t.track_id); setOpen(false); setDraft(""); setActive(0); };
  return <div className="track-autocomplete" onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false); }}>
    <label htmlFor={id}>Racetrack</label>
    <input id={id} type="search" autoComplete="off" placeholder="Search racetrack…" role="combobox" aria-autocomplete="list" aria-expanded={open} aria-controls={id+"-list"} aria-activedescendant={open && options[active] ? id+"-"+active : undefined}
      value={open ? draft : chosen ? display(chosen) : selected}
      onFocus={() => { setDraft(""); setActive(0); setOpen(true); }}
      onChange={e => { setDraft(e.target.value); setActive(0); setOpen(true); }}
      onKeyDown={e => {
        if (e.key === "ArrowDown") { e.preventDefault(); setOpen(true); setActive(i => Math.min(i+1, Math.max(0, options.length-1))); }
        if (e.key === "ArrowUp") { e.preventDefault(); setActive(i => Math.max(0,i-1)); }
        if (e.key === "Enter" && open && options[active]) { e.preventDefault(); choose(options[active]); }
        if (e.key === "Escape") { e.preventDefault(); setOpen(false); }
      }} />
    {open && <ul id={id+"-list"} role="listbox" className="track-suggestions">
      {options.map((t,i) => <li key={t.track_id} id={id+"-"+i} role="option" aria-selected={active===i} onMouseDown={e=>e.preventDefault()} onClick={()=>choose(t)}>{display(t)}{t.name && t.name !== t.track_id && <small>{t.track_id}</small>}</li>)}
      {!options.length && <li role="presentation" className="muted">No matching racetracks</li>}
    </ul>}
  </div>;
}

type HorseOption = { horse_id: string; name: string };
function HorseSearch({ selected, onSelect }: { selected: HorseOption | null; onSelect: (horse: HorseOption | null) => void }) {
  const id = useId();
  const [draft, setDraft] = useState("");
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  useEffect(() => { const timer = setTimeout(() => setQuery(draft.trim()), 200); return () => clearTimeout(timer); }, [draft]);
  const { data, error } = useApi<{ horses: HorseOption[] }>(open && query.length >= 2 && query === draft.trim() ? "/api/history/horses?" + new URLSearchParams({q:query}) : null);
  const options = open && query === draft.trim() ? data?.horses ?? [] : [];
  const choose = (horse: HorseOption) => { onSelect(horse); setOpen(false); setDraft(""); setActive(0); };
  return <div className="track-autocomplete" onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false); }}>
    <label htmlFor={id}>Horse name</label>
    <input id={id} type="search" autoComplete="off" placeholder="Search horse name…" role="combobox" aria-autocomplete="list" aria-expanded={open} aria-controls={id+"-list"} aria-activedescendant={open && options[active] ? id+"-"+active : undefined}
      value={open ? draft : selected?.name || ""}
      onFocus={() => { setDraft(selected?.name || ""); setActive(0); setOpen(true); }}
      onChange={e => { setDraft(e.target.value); setActive(0); setOpen(true); if (!e.target.value) onSelect(null); }}
      onKeyDown={e => {
        if (e.key === "ArrowDown") { e.preventDefault(); setOpen(true); setActive(i => Math.min(i+1, Math.max(0,options.length-1))); }
        if (e.key === "ArrowUp") { e.preventDefault(); setActive(i => Math.max(0,i-1)); }
        if (e.key === "Enter" && open && options[active]) { e.preventDefault(); choose(options[active]); }
        if (e.key === "Escape") { e.preventDefault(); setOpen(false); }
      }} />
    {open && <ul id={id+"-list"} role="listbox" className="track-suggestions">
      {options.map((horse,i) => <li key={horse.horse_id} id={id+"-"+i} role="option" aria-selected={active===i} onMouseDown={e=>e.preventDefault()} onClick={()=>choose(horse)}>{horse.name}</li>)}
      {!options.length && <li role="presentation" className="muted">{draft.trim().length < 2 ? "Type at least two characters" : query !== draft.trim() || (!data && !error) ? "Searching…" : error ? "Search unavailable" : "No matching horses"}</li>}
    </ul>}
  </div>;
}

export function History({ embedded = false, initialTrack = "", dimension = "", value = "", scope = "" }: { embedded?: boolean; initialTrack?: string; dimension?: string; value?: string; scope?: string }) {
  const [from, setFrom] = useState(initialTrack || dimension ? "" : shiftDate(todayET(), -30));
  const [to, setTo] = useState(todayET());
  const [track, setTrack] = useState(initialTrack);
  const [horse, setHorse] = useState<HorseOption | null>(null);
  const { data: directory } = useApi<{ tracks: TrackOption[] }>("/api/tracks");
  const tracks = directory?.tracks ?? [];
  const trackName = (id: string) => tracks.find(t => t.track_id === id)?.name || id;
  const [page, setPage] = useState(0);
  const [selected, setSelected] = useState<Row | null>(null);
  const q = new URLSearchParams({ from, to, page: String(page) });
  if (track) q.set("track", track.trim());
  if (horse) q.set("horse", horse.horse_id);
  if (dimension) { q.set("dimension", dimension); q.set("value", value); q.set("scope", scope); }
  const { data, error } = useApi<{ rows: Row[] }>(`/api/history?${q}`);
  return (
    <>
      <div className="page-head">
        <div>
          <h1>{embedded ? "Race history" : "History"}{track && ` · ${trackName(track)}`}</h1>
          <p className="muted">Review every locked pick and result. Top Pick P/L uses a flat $2 win bet. Recommended Bets P/L uses the suggested wagers.</p>
        </div>
      </div>
      {horse && <p className="notice">Races featuring <Link to={"/stables/" + encodeURIComponent(horse.horse_id)}>{horse.name}</Link>. Top pick and wager results still refer to Rein Man’s selections for each race.</p>}
      {dimension && <p className="notice">Filtered by <b>{dimension.replace(/_/g, " ")}: {dimension === "wager_type" ? wagerLabel(value) : value}</b> · {scope === "wagers" ? "Matching settled wagers only" : "Recorded graded selections"} · <Link to="/performance?view=history">Clear breakdown filter</Link></p>}
      <section className="filters">
        <label>From <input type="date" value={from} onChange={(e) => { setFrom(e.target.value); setPage(0); }} /></label>
        <label>To <input type="date" value={to} onChange={(e) => { setTo(e.target.value); setPage(0); }} /></label>
        <TrackSearch tracks={tracks} selected={track} onSelect={id => { setTrack(id); setPage(0); }} />
        <HorseSearch selected={horse} onSelect={h => { setHorse(h); setPage(0); }} />
        {horse && <button className="btn ghost" onClick={() => { setHorse(null); setPage(0); }}>All horses</button>}
        {track && <button className="btn ghost" onClick={() => { setTrack(""); setPage(0); }}>All tracks</button>}
      </section>
      {error && <ErrorBox error={error} />}
      {!data && !error && <Loading />}
      {data && data.rows.length === 0 && <Empty>No locked selections in this range yet.</Empty>}
      {data && data.rows.length > 0 && (
        <section className="card">
          <div className="table-wrap">
            <table className="data">
              <thead>
                <tr><th>Date</th><th>Race</th><th>Top pick</th><th className="num">Odds</th><th>Top pick finish</th><th className="hide-sm">Winner rank</th><th>Conf.</th><th className="num">Top Pick P/L</th><th>Recommended bets</th><th className="num">Recommended Bets P/L</th><th className="hide-sm">Locked</th></tr>
              </thead>
              <tbody>
                {data.rows.map((r) => {
                  const unsettled = r.unpriced_wagers ? "Payoff unavailable" : r.pending_wagers > 0 ? "Pending" : null;
                  return <tr key={r.race_id}>
                    <td>{fmtDate(r.race_date)}</td>
                    <td><Link to={`/race/${r.race_id}`}><b>{trackName(r.track_id)}</b> R{r.race_number}</Link></td>
                    <td><HorseNumber number={r.top1} /> {r.top1_name}</td>
                    <td className="num">{odds(r.top1_odds)}</td>
                    <td>{r.status == null ? <span className="muted">Pending</span> : r.status !== "graded" ? <span className="muted">{r.status.replace("_", " ")}</span> :
                      r.top1_finish === 1 ? <span className="hit">1st</span> : r.top1_finish ? ordinal(r.top1_finish) : "Unplaced"}</td>
                    <td className="hide-sm">{r.winner_rank ? ordinal(r.winner_rank) : "—"}</td>
                    <td><Confidence level={r.confidence} /></td>
                    <td className="num"><TopPickProfit row={r} /></td>
                    <td>{r.wager_count === 1 && r.wager_type ? <><span>{wagerLabel(r.wager_type)} <HorseSelection selection={r.wager_selection} /></span><br /><span className={`res ${r.wager_status ?? ""}`}>{r.wager_status?.replace(/_/g, " ") ?? "Pending"}</span></> : r.wager_count > 1 ? <button type="button" className="linkish" onClick={() => setSelected(r)}>{r.wager_count} bets</button> : <span className="muted">Pass</span>}</td>
                    <td className="num">{r.wagered ? <button type="button" className="btn ghost small" onClick={() => setSelected(r)} aria-label={`View wagers for ${r.track_id} race ${r.race_number}`}><span className={unsettled ? "muted" : profitClass(r.returned - r.wagered)}>{unsettled ?? profit(r.returned - r.wagered)} ▾</span></button> : <span className="muted">Pass</span>}</td>
                    <td className="hide-sm small muted">{stamp(r.created_at)}</td>
                  </tr>;
                })}
              </tbody>
            </table>
          </div>
          <div className="pager">
            <button className="btn ghost" disabled={page === 0} onClick={() => setPage(page - 1)}>‹ Newer</button>
            <button className="btn ghost" disabled={data.rows.length < 100} onClick={() => setPage(page + 1)}>Older ›</button>
          </div>
        </section>
      )}
      {selected && <WagerBreakdown key={selected.race_id} row={selected} dimension={dimension} value={value} scope={scope} onClose={() => setSelected(null)} />}
    </>
  );
}
