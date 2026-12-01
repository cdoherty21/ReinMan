import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Link } from "../main";
import { dayName, fmtDate, longDate, money, postTime, shiftDate, surfaceName, todayET, useApi, wagerLabel } from "../lib";
import { isUpcoming, playsOf } from "../plays";
import { HorseNumber, Confidence, DatePicker, Decision, Empty, ErrorBox, Loading, useDateParam } from "./common";

export type RaceRow = {
  race_id: string; track_id: string; track_name: string | null; race_number: number; post_time: string | null;
  surface: string | null; distance_desc: string | null; distance_yards: number | null; race_class: string | null;
  race_type: string | null; purse: number | null; track_condition: string | null; status: string; is_cancelled: number;
  prediction_id: number | null; top1: string | null; top2: string | null; top3: string | null; value_pick: string | null;
  dark_horse: string | null; confidence: string | null; decision: string | null; model_version: string | null;
  predicted_at: string | null; field_size: number; locked: number | null; winner: string | null;
  top1_finish: number | null; grade_status: string | null;
  wagers?: Bet[];
  runners?: { program_number: string; horse_name: string; horse_id: string | null; scratched?: number }[];
  top1_name?: string; top2_name?: string; top3_name?: string; value_pick_name?: string; dark_horse_name?: string;
};

type Bet = { wager_type: string; selection: string; cost: number; status: string | null; payout: number | null };

function PlayOutcome({ r, now }: { r: RaceRow; now: number }) {
  if (isUpcoming(r, now)) return <span className="tag">Upcoming</span>;
  const bets = r.wagers ?? [];
  if (!bets.length || bets.some((b) => b.status == null)) return <span className="muted small">Result pending</span>;
  if (bets.some((b) => b.status === "unpriced" || b.payout == null)) {
    return <span className="muted small">Payoff unavailable</span>;
  }
  const cost = bets.reduce((t, b) => t + b.cost, 0);
  const back = bets.reduce((t, b) => t + (b.payout ?? 0), 0);
  const net = Math.round((back - cost) * 100) / 100;
  if (bets.every((b) => b.status === "refunded")) return <span className="muted small">Refunded</span>;
  if (net === 0) return <span className="muted small">Break even</span>;
  return <span className={net > 0 ? "pos" : "neg"}><b>{net > 0 ? "Won" : "Lost"}</b> {money(Math.abs(net))}</span>;
}

function PlaysList({ rows, now }: { rows: RaceRow[]; now: number }) {
  if (!rows.length) return <p className="muted">No plays recorded for this day.</p>;
  return (
    <ul className="bets plays-list">
      {rows.map((r) => (
        <li key={r.race_id}>
          <div className="today-bet-row">
            <span className="when">{postTime(r.post_time)}</span>
            <Link to={`/race/${r.race_id}`} className="where">{trackLabel(r)} R{r.race_number}</Link>
            <PickCell r={r} />
            <span className="play-bets small">
              {(r.wagers ?? []).map((b, i) => (
                <span key={i}>{wagerLabel(b.wager_type)} {b.selection} · {money(b.cost)}</span>
              ))}
            </span>
            <PlayOutcome r={r} now={now} />
          </div>
        </li>
      ))}
    </ul>
  );
}

export function distance(r: { distance_desc: string | null; distance_yards: number | null }) {
  if (r.distance_desc) return r.distance_desc;
  if (!r.distance_yards) return "—";
  const f = r.distance_yards / 220;
  return f >= 8 ? `${(r.distance_yards / 1760).toFixed(2).replace(/\.?0+$/, "")} mi` : `${f.toFixed(1).replace(/\.0$/, "")}f`;
}

function trackLabel(r: Pick<RaceRow, "track_id" | "track_name">) {
  const raw = r.track_name || r.track_id;
  const normalized = raw.trim().replace(/[_-]+/g, " ").replace(/\s+/g, " ");
  if (/^los alamitos(?: quarter horse)?$/i.test(normalized)) return "Los Alamitos";
  if (/^(mnr|mountaineer(?: park)?)$/i.test(normalized)) return "Mountaineer";
  return normalized === normalized.toUpperCase() && normalized.length > 4
    ? normalized.toLowerCase().replace(/\b\w/g, (s) => s.toUpperCase())
    : normalized;
}

function RankedNumber({ number, r }: { number: string | null; r: RaceRow }) {
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState({ left: 0, top: 0 });
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLSpanElement>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const cancelClose = () => { if (timer.current !== null) clearTimeout(timer.current); timer.current = null; };
  const closeSoon = () => { cancelClose(); timer.current = setTimeout(() => setOpen(false), 220); };
  const show = () => {
    cancelClose();
    const rect = trigger.current?.getBoundingClientRect();
    if (!rect) return;
    setPosition({ left: Math.max(8, Math.min(rect.left, window.innerWidth - 256)), top: rect.bottom + 180 > window.innerHeight ? Math.max(8, rect.top - 150) : rect.bottom + 5 });
    setOpen(true);
  };
  useEffect(() => {
    if (!open) return;
    const close = () => setOpen(false);
    const outside = (e: PointerEvent) => {
      if (e.target instanceof Node && !trigger.current?.contains(e.target) && !panel.current?.contains(e.target)) close();
    };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") { close(); trigger.current?.focus(); setOpen(false); } };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", key);
    window.addEventListener("resize", close);
    window.addEventListener("scroll", close, true);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", key);
      window.removeEventListener("resize", close);
      window.removeEventListener("scroll", close, true);
      if (timer.current !== null) clearTimeout(timer.current);
    };
  }, [open]);
  if (!number) return <span className="ranked-number muted" aria-label="No prediction">—</span>;
  const horse = r.runners?.find(h => h.program_number === number);
  const name = horse?.horse_name || (number === r.top1 ? r.top1_name : number === r.top2 ? r.top2_name : number === r.top3 ? r.top3_name : number === r.value_pick ? r.value_pick_name : number === r.dark_horse ? r.dark_horse_name : undefined);
  const raceLink = "/race/" + encodeURIComponent(r.race_id);
  return <span className="ranked-number">
    <button type="button" ref={trigger} className="horse-number-trigger" aria-label={`Horse ${number}${name ? ": " + name : ""}${horse?.scratched ? ", scratched" : ""}, details`} aria-expanded={open}
      onMouseEnter={show} onMouseLeave={closeSoon} onFocus={show}
      onBlur={e => { if (!panel.current?.contains(e.relatedTarget)) closeSoon(); }}
      onClick={e => { e.preventDefault(); e.stopPropagation(); show(); panel.current?.querySelector("a")?.focus(); }}
      onKeyDown={e => { if (e.key === "Tab" && !e.shiftKey && open) { const first = panel.current?.querySelector("a"); if (first) { e.preventDefault(); first.focus(); } } }}>
      <HorseNumber number={number} />
    </button>
    {open && createPortal(<span ref={panel} className="horse-number-popover" style={{ left: position.left, top: position.top }} onMouseEnter={cancelClose} onMouseLeave={closeSoon} onFocus={cancelClose} onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget) && e.relatedTarget !== trigger.current) closeSoon(); }} onClick={e => e.stopPropagation()}>
      {horse?.horse_id ? <Link to={"/stables/" + encodeURIComponent(horse.horse_id)} className="horse-popover-name">{name || "View horse profile"} ↗</Link> : <strong>{name || "Horse " + number}</strong>}
      {horse?.scratched ? <small>Scratched</small> : null}
      {!horse?.horse_id && <small className="muted">Profile unavailable</small>}
      <Link to={raceLink}>{trackLabel(r)} · Race {r.race_number} ›</Link>
      {r.post_time && <small className="muted">{postTime(r.post_time)}</small>}
    </span>, document.body)}
  </span>;
}

function PickCell({ r }: { r: RaceRow }) {
  if (!r.top1) return <span className="muted">Awaiting analysis</span>;
  return (
    <span className="today-pick-grid">
      {([["1st", r.top1], ["2nd", r.top2], ["3rd", r.top3]] as const).map(([rank, number]) => (
        <span className="today-pick-slot" key={rank}>
          <span className="today-pick-rank">{rank}</span>
          <RankedNumber number={number} r={r} />
        </span>
      ))}
      <strong className="today-pick-name">{r.top1_name || "Top pick"}</strong>
    </span>
  );
}

export function Today() {
  const [date, setDate] = useDateParam();
  const { data, error } = useApi<{ date: string; races: RaceRow[] }>(`/api/today?date=${date}`);
  const races = data?.races ?? [];
  const now = Date.now();
  const upcoming: RaceRow[] = [], done: RaceRow[] = [], pending: RaceRow[] = [];
  for (const race of races) {
    if (isUpcoming(race, now)) upcoming.push(race);
    else if (race.is_cancelled || race.status === "cancelled" || race.status === "official" || race.winner) done.push(race);
    else pending.push(race);
  }
  const tracks = [...new Map(races.map((r) => [r.track_id, trackLabel(r)])).entries()];
  // Every play Rein Man made today: locked plays for races already run, plus plays still to come.
  const playSets = playsOf(races, now);
  const plays = playSets.upcoming;
  const allPlays = playSets.all;
  const [showPlays, setShowPlays] = useState(() => new URLSearchParams(location.search).get("plays") === "1");
  const togglePlays = () => {
    const next = !showPlays;
    setShowPlays(next);
    const u = new URL(location.href);
    if (next) u.searchParams.set("plays", "1"); else u.searchParams.delete("plays");
    history.replaceState(null, "", u.pathname + u.search);
    if (next) requestAnimationFrame(() => document.getElementById("plays-list")?.scrollIntoView({ block: "nearest" }));
  };
  const values = upcoming.filter((r) => r.value_pick && r.value_pick !== r.top1);
  return (
    <>
      <div className="page-head">
        <div>
          <h1>{date === todayET() ? "Today" : longDate(date)}</h1>
          <p className="muted">Race card for {dayName(date)} {fmtDate(date)}</p>
        </div>
        <DatePicker date={date} onChange={setDate} />
      </div>
      {error && <ErrorBox error={error} />}
      {!data && !error && <Loading />}
      {data && races.length === 0 && (
        <Empty>
          No race cards yet. Check back once entries are available.
        </Empty>
      )}
      {races.length > 0 && (
        <>
          <section className="strip" aria-label="Summary">
            <div><b>{tracks.length}</b><span>{tracks.length === 1 ? "Track" : "Tracks"}</span></div>
            <div><b>{races.length}</b><span>{races.length === 1 ? "Race" : "Races"}</span></div>
            <div><b>{upcoming.length}</b><span>To run</span></div>
            <div className={allPlays.length > 0 ? "gold" : ""}>
              <button className="strip-btn" onClick={togglePlays} aria-expanded={showPlays} aria-controls="plays-list">
                <b>{allPlays.length}</b><span>{allPlays.length === 1 ? "Play" : "Plays"}</span>
                <span className="strip-caret" aria-hidden="true">{showPlays ? "▴" : "▾"}</span>
              </button>
            </div>
          </section>
          {showPlays && (
            <section className="card" id="plays-list">
              <h2>Rein Man's Plays · {fmtDate(date)}</h2>
              <PlaysList rows={allPlays} now={now} />
            </section>
          )}
          <section className="chips" aria-label="Racetracks">
            <span className="chips-label">{tracks.length === 1 ? "Track" : "Tracks"}</span>
            {tracks.map(([id, name]) => (
              <Link key={id} to={`/cards?date=${date}&track=${id}`} className="chip">{name}</Link>
            ))}
          </section>

          {upcoming.length === 0 && pending.length === 0 && (
            <section className="card rest">
              <div className="rest-icon" aria-hidden="true">✓</div>
              <div className="rest-text">
                <h2>The day's racing is complete</h2>
                <p className="muted">
                  All races are official or cancelled.{allPlays.length === 0 && " Nothing cleared Rein Man's value threshold, and he's happy to wait."}
                </p>
              </div>
              <button className="btn ghost" onClick={() => setDate(shiftDate(date, 1))}>
                Next card: {dayName(shiftDate(date, 1), "short")} {fmtDate(shiftDate(date, 1))} ›
              </button>
            </section>
          )}

          {upcoming.length > 0 && <section className="card">
            <h2>Rein Man's Best Bets</h2>
            {plays.length === 0 ? (
              <p className="muted">No qualifying bets at current prices.</p>
            ) : (
              <ul className="bets">
                {plays.slice(0, 8).map((r) => (
                  <li key={r.race_id}>
                    <div className="today-bet-row">
                      <span className="when">{postTime(r.post_time)}</span>
                      <Link to={`/race/${r.race_id}`} className="where">{trackLabel(r)} R{r.race_number}</Link>
                      <PickCell r={r} />
                      <Confidence level={r.confidence} />
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>}

          {values.length > 0 && (
            <section className="card">
              <h2>Value Opportunities</h2>
              <ul className="bets">
                {values.slice(0, 8).map((r) => (
                  <li key={r.race_id}>
                    <div className="today-bet-row">
                      <span className="when">{postTime(r.post_time)}</span>
                      <Link to={`/race/${r.race_id}`} className="where">{trackLabel(r)} R{r.race_number}</Link>
                      <span><span className="tag value">Value</span> <RankedNumber number={r.value_pick} r={r} /> {r.value_pick_name}</span>
                      {r.dark_horse && <span><span className="tag dark">Dark horse</span> <RankedNumber number={r.dark_horse} r={r} /> {r.dark_horse_name}</span>}
                    </div>
                  </li>
                ))}
              </ul>
            </section>
          )}

          {upcoming.length > 0 && (
            <section className="card">
              <h2>Upcoming Races</h2>
              <RaceTable rows={upcoming} />
            </section>
          )}
          {pending.length > 0 && (
            <section className="card">
              <h2>Awaiting updates</h2>
              <RaceTable rows={pending} completed />
            </section>
          )}
          {done.length > 0 && (
            <section className="card">
              <h2>Results</h2>
              <RaceTable rows={done} completed />
            </section>
          )}
        </>
      )}
    </>
  );
}

/** "6f Dirt · Allowance · 9 runners · Fast", leaving out anything not yet known. */
export function conditions(r: RaceRow) {
  const dist = r.distance_desc || r.distance_yards ? distance(r) : "";
  const course = [dist, r.surface ? surfaceName(r.surface) : ""].filter(Boolean).join(" ");
  return [course, r.race_class || r.race_type, r.field_size ? `${r.field_size} runners` : "", r.track_condition]
    .filter(Boolean)
    .join(" · ");
}

function Outcome({ r }: { r: RaceRow }) {
  if (r.is_cancelled || r.status === "cancelled") return <span className="outcome void">Cancelled</span>;
  if (!r.post_time && r.status === "scheduled") return <span className="muted">Post time pending</span>;
  const scratched = r.grade_status === "top1_scratched"
    || r.runners?.some(horse => horse.program_number === r.top1 && horse.scratched);
  if (!r.winner && scratched) return <span className="outcome void" title="Rein Man's top pick was scratched">Scratched</span>;
  if (!r.winner) return <span className="muted">{r.locked ? "Locked · awaiting result" : r.top1 ? "Awaiting result" : "No pick made"}</span>;
  const f = r.top1_finish;
  const kind = scratched ? "void" : f === 1 ? "won" : f && f <= 3 ? "placed" : f ? "lost" : "void";
  const label = scratched ? "Scratched" : f === 1 ? "Won" : f ? `Pick ${ordinal(f)}` : "No pick";
  return (
    <span className="result-line">
      <span className={`outcome ${kind}`} title={scratched ? "Rein Man's top pick was scratched" : undefined}>{label}</span>
      <span className="muted small winner">Winner {r.winner.split(",").map(n => <RankedNumber key={n} number={n.trim()} r={r} />)}</span>
    </span>
  );
}

export function RaceTable({ rows, completed }: { rows: RaceRow[]; completed?: boolean }) {
  return (
    <>
    <div className="table-wrap race-table-desktop">
      <table className="data today-race-table">
        <thead>
          <tr>
            <th className="ctr">Post</th><th>Race</th><th className="hide-sm">Conditions</th><th className="ctr" scope="col">1st</th><th className="ctr" scope="col">2nd</th><th className="ctr" scope="col">3rd</th><th scope="col">Top pick</th>
            <th className="ctr">Conf.</th><th>{completed ? "Result" : "Call"}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.race_id} className={r.is_cancelled ? "cancelled" : ""}>
              <td className="ctr num">{r.post_time ? postTime(r.post_time) : ""}</td>
              <td><Link to={`/race/${r.race_id}`}><b>{trackLabel(r)}</b> R{r.race_number}</Link></td>
              <td className="hide-sm muted">{conditions(r)}</td>
              <td className="ctr today-rank"><RankedNumber number={r.top1} r={r} /></td>
              <td className="ctr today-rank"><RankedNumber number={r.top2} r={r} /></td>
              <td className="ctr today-rank"><RankedNumber number={r.top3} r={r} /></td>
              <td className="today-top-name">{r.top1 ? (r.top1_name || "Top pick") : <span className="muted">Awaiting analysis</span>}</td>
              <td className="ctr">{r.confidence ? <Confidence level={r.confidence} /> : null}</td>
              <td>
                {completed || r.winner || r.is_cancelled || r.locked ? (
                  <Outcome r={r} />
                ) : (
                  <Decision d={r.decision} />
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
    <ul className="race-list-mobile">
      {rows.map((r) => (
        <li key={r.race_id} className={r.is_cancelled ? "cancelled" : ""}>
          <div className="race-list-link">
            <div className="race-list-header">
              <div><Link to={`/race/${r.race_id}`}><strong>{trackLabel(r)} · R{r.race_number}</strong></Link>{r.post_time && <span className="race-list-time">{postTime(r.post_time)}</span>}</div>
              {r.confidence && <Confidence level={r.confidence} />}
            </div>
            <PickCell r={r} />
            <div className="race-list-result">
              {completed || r.winner || r.is_cancelled || r.locked ? <Outcome r={r} /> : <Decision d={r.decision} />}
              <Link to={`/race/${r.race_id}`} className="race-list-arrow">Race details ›</Link>
            </div>
          </div>
        </li>
      ))}
    </ul>
    </>
  );
}

export function ordinal(n: number) {
  const s = ["th", "st", "nd", "rd"], v = n % 100;
  return n + (s[(v - 20) % 10] || s[v] || s[0]);
}
