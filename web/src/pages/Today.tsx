import { useState } from "react";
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
  top1_name?: string; top2_name?: string; top3_name?: string; value_pick_name?: string; dark_horse_name?: string;
};

type Bet = { wager_type: string; selection: string; cost: number; status: string | null; payout: number | null };

function PlayOutcome({ r, now }: { r: RaceRow; now: number }) {
  if (isUpcoming(r, now)) return <span className="tag">Upcoming</span>;
  const bets = r.wagers ?? [];
  if (!bets.length || bets.some((b) => b.status == null)) return <span className="muted small">Result pending</span>;
  const cost = bets.reduce((t, b) => t + b.cost, 0);
  const back = bets.reduce((t, b) => t + (b.payout ?? 0), 0);
  const net = back - cost;
  if (bets.every((b) => b.status === "refunded")) return <span className="muted small">Refunded</span>;
  return <span className={net >= 0 ? "pos" : "neg"}><b>{net >= 0 ? "Won" : "Lost"}</b> {money(Math.abs(net))}</span>;
}

function PlaysList({ rows, now }: { rows: RaceRow[]; now: number }) {
  if (!rows.length) return <p className="muted">No plays recorded for this day.</p>;
  return (
    <ul className="bets plays-list">
      {rows.map((r) => (
        <li key={r.race_id}>
          <Link to={`/race/${r.race_id}`}>
            <span className="when">{postTime(r.post_time)}</span>
            <span className="where">{trackLabel(r)} R{r.race_number}</span>
            <PickCell r={r} />
            <span className="play-bets small">
              {(r.wagers ?? []).map((b, i) => (
                <span key={i}>{wagerLabel(b.wager_type)} {b.selection} · {money(b.cost)}</span>
              ))}
            </span>
            <PlayOutcome r={r} now={now} />
          </Link>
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

function RankedNumber({ number }: { number: string | null }) {
  return number
    ? <span className="ranked-number"><HorseNumber number={number} /></span>
    : <span className="ranked-number muted" aria-label="No prediction">—</span>;
}

function PickCell({ r }: { r: RaceRow }) {
  if (!r.top1) return <span className="muted">Awaiting analysis</span>;
  return (
    <span className="today-pick-grid">
      {([["1st", r.top1], ["2nd", r.top2], ["3rd", r.top3]] as const).map(([rank, number]) => (
        <span className="today-pick-slot" key={rank}>
          <span className="today-pick-rank">{rank}</span>
          <RankedNumber number={number} />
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
  const upcoming = races.filter((r) => isUpcoming(r, now));
  const done = races.filter((r) => !upcoming.includes(r));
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

          {upcoming.length === 0 && (
            <section className="card rest">
              <div className="rest-icon" aria-hidden="true">✓</div>
              <div className="rest-text">
                <h2>The day's racing is complete</h2>
                <p className="muted">
                  Every race has been run.{allPlays.length === 0 && " Nothing cleared Rein Man's value threshold, and he's happy to wait."}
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
                    <Link to={`/race/${r.race_id}`}>
                      <span className="when">{postTime(r.post_time)}</span>
                      <span className="where">{trackLabel(r)} R{r.race_number}</span>
                      <PickCell r={r} />
                      <Confidence level={r.confidence} />
                    </Link>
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
                    <Link to={`/race/${r.race_id}`}>
                      <span className="when">{postTime(r.post_time)}</span>
                      <span className="where">{trackLabel(r)} R{r.race_number}</span>
                      <span><span className="tag value">Value</span> <HorseNumber number={r.value_pick} /> {r.value_pick_name}</span>
                      {r.dark_horse && <span><span className="tag dark">Dark horse</span> <HorseNumber number={r.dark_horse} /> {r.dark_horse_name}</span>}
                    </Link>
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
  if (r.is_cancelled) return <span className="outcome void">Cancelled</span>;
  if (!r.winner) return <span className="muted">{r.locked ? "Locked · awaiting result" : r.top1 ? "Awaiting result" : "No pick made"}</span>;
  const f = r.top1_finish;
  const kind = f === 1 ? "won" : f && f <= 3 ? "placed" : f ? "lost" : "void";
  const label = f === 1 ? "Won" : f ? `Pick ${ordinal(f)}` : "No pick";
  return (
    <span>
      <span className={`outcome ${kind}`}>{label}</span> <span className="muted small">Winner <HorseNumber number={r.winner} /></span>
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
              <td className="ctr today-rank"><RankedNumber number={r.top1} /></td>
              <td className="ctr today-rank"><RankedNumber number={r.top2} /></td>
              <td className="ctr today-rank"><RankedNumber number={r.top3} /></td>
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
          <Link to={`/race/${r.race_id}`} className="race-list-link">
            <div className="race-list-header">
              <div><strong>{trackLabel(r)} · R{r.race_number}</strong>{r.post_time && <span className="race-list-time">{postTime(r.post_time)}</span>}</div>
              {r.confidence && <Confidence level={r.confidence} />}
            </div>
            <PickCell r={r} />
            <div className="race-list-result">
              {completed || r.winner || r.is_cancelled || r.locked ? <Outcome r={r} /> : <Decision d={r.decision} />}
              <span className="race-list-arrow" aria-hidden="true">›</span>
            </div>
          </Link>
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
