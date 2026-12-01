import { Component, type ReactNode, useEffect, useState } from "react";
import { api, pct, useApi } from "../lib";
import { Link } from "../main";
import { ErrorBox, Loading } from "./common";

type LockedPrediction = {
  race_id: string; race_date: string; track_id: string; race_number: number;
  model_version: string; rank: number; win_prob: number;
  scratched: number; is_cancelled: number; finish_position: number | null;
};

type Horse = {
  predictions?: LockedPrediction[];

  horse_id: string; horse_name: string; trainer_name?: string; jockey_name?: string;
  sire?: string; dam?: string; dam_sire?: string; favorite: number;
  identity: Record<string, string>; biography?: {foaling_year?:number;foaling_date?:string;source?:string;dam?:string;sire?:string;sire_sire?:string;sire_dam?:string;dam_sire?:string;dam_dam?:string;reported_country?:string;reported_sex?:string}; record?: {starts:number; wins:number; places:number; shows:number; recent:number[]; classification:string; confidence:string; reason:string; weakness:string};
  next?: {track_condition?:string;weather_desc?:string;temp_f?:number;race_class?:string;post_position?:number;jockey_name?:string;trainer_name?:string;race_id:string; race_date:string; track_id:string; race_number:number; post_time:string; source?:string; odds_recorded_at?:string; surface:string; distance_yards:number; win_prob?:number; fair_odds?:number; live_odds?:number; ml_odds?:number; verdict:string; confidence?:string; factors?:string[]};
  archive_wins?:number; recorded_starts?:number; recorded_wins?:number; recorded_itm?:number; race_date?:string; track_id?:string; entry?:{track_id:string;race_date:string; race_number:number;race_id:string};
  recent_form?:number[]; retrieved_at?:string;
  archive?:boolean; winnerRecords?:Record<string,unknown>[];
  form?:{age?:number;sex?:string;sire?:string;dam?:string;country?:string;careerPrizeMoney?:number;last20Starts?:string;form?:string;stats?:Record<string,{starts?:number;wins?:number;places?:number}>};
  insights?:{strengths:string[];weaknesses:string[];behavior:string[];preparation:string[];fitness:string[];speed:string[]}; connections?:{owners:string[];trainers:string[];jockeys:string[]}; speedFigures?:number[]; provenance?:Record<string,{source:string;date:string}>;
  tripHistory?: { date: string; track: string; finish: number; first_call: number | null; comment: string; source: string }[];
  speedHistory?: { date: string; track: string; value: number; source: string }[];
  evidence?:string[]; workouts?:Record<string,unknown>[]; pastPerformances?:Record<string,unknown>[];
  opponents?: {horse_name:string}[];
  preferences?: Record<string,{starts:number;itm:number}>;
  history?: {race_id:string; race_date:string; track_id:string; race_number:number; surface:string; distance_yards:number; race_class?:string; track_condition?:string; purse?:number; post_position?:number; live_odds?:number; finish_position:number|null; scratched:number; jockey_name:string; trainer_name:string; medication?:string; equipment?:string; details?:Record<string,unknown>}[];
  news?: {title:string;source:string;url:string;published_at:string;kind:string;sentence:string}[];
};
type Directory = {horses:Horse[];after:string|null};
const href = (horse: Horse) => "/stables/" + encodeURIComponent(horse.horse_id);
function RacingSummary({horse}:{horse:Horse}) {
  const form = Array.isArray(horse.record?.recent) ? horse.record.recent : Array.isArray(horse.recent_form) ? horse.recent_form : [];
  const starts = horse.archive && !horse.record?.starts ? undefined : horse.record?.starts ?? horse.recorded_starts;
  const wins = horse.record?.wins ?? horse.recorded_wins;
  const itm = horse.record ? horse.record.wins + horse.record.places + horse.record.shows : horse.recorded_itm;
  const entry = horse.next || horse.entry;
  return <div className="stable-summary">
    <div className="stable-summary-label">Recent form <span>Latest first</span></div>
    {form.length ? <div className="stable-form">{form.map((finish,i)=><span key={i} className={finish===1?"win":finish<=3?"placed":""}>{finish}</span>)}</div> : <p className="small">{typeof horse.form?.last20Starts==="string" && horse.form.last20Starts ? horse.form.last20Starts : "Awaiting recorded finishes"}</p>}
    {starts!=null ? <div className="stable-summary-stats"><div><strong>{starts}</strong><span>Recorded starts</span></div><div><strong>{wins??"—"}</strong><span>Wins</span></div><div><strong>{starts>0&&itm!=null?Math.round(itm/starts*100)+"%":"—"}</strong><span>Top three</span></div></div> : horse.archive && <p className="small">{horse.archive_wins!=null ? horse.archive_wins+" archived winner records" : horse.winnerRecords?.length ? horse.winnerRecords.length+" archived winner records" : "Historical record"}{horse.track_id?" · "+horse.track_id:""} {horse.race_date||""}</p>}
    <div className="stable-summary-entry">{entry?<Link to={"/race/"+encodeURIComponent(entry.race_id)}>{entry.track_id} · R{entry.race_number} · {entry.race_date}</Link>:<span>Awaiting next entry</span>}</div>
  </div>;
}
function NextRace({horse}:{horse:Horse}) {
  const next=horse.next;
  return next ? <div className="stable-next"><strong>{next.verdict}</strong><p><Link to={"/race/"+encodeURIComponent(next.race_id)}>{next.track_id} · Race {next.race_number} · {next.race_date}</Link></p><p className="small">{new Date(next.post_time).toLocaleString()} · {next.surface || "Surface unknown"}</p><p className="small">Win probability {next.win_prob == null ? "—" : (next.win_prob*100).toFixed(1)+"%"} · Fair odds {next.fair_odds?.toFixed(2) ?? "—"} · Last recorded live odds {next.live_odds?.toFixed(2) ?? "—"} {next.live_odds==null && next.ml_odds!=null ? "· Morning line "+next.ml_odds : ""}</p>
  {[next.race_class,next.track_condition,next.weather_desc,next.post_position?"Post "+next.post_position:null,next.jockey_name].filter(Boolean).length>0&&<p className="small">{[next.race_class,next.track_condition,next.weather_desc,next.post_position?"Post "+next.post_position:null,next.jockey_name].filter(Boolean).join(" · ")}</p>}
  {next.factors?.length?<details><summary>Matchup evidence</summary><ul>{next.factors.slice(0,14).map((f,i)=><li key={i}>{f}</li>)}</ul></details>:null}
  {next.source && <p className="small muted">Race feed: {next.source} · Model confidence: {next.confidence||"Unknown"}</p>}
  {horse.opponents?.length ? <p className="small">Opponents: {horse.opponents.map(o=>o.horse_name).join(", ")}</p>:null}</div> : <p className="muted">Awaiting next entry.</p>;
}
function HorseCard({horse,featured=false,selected,onSelect}:{horse:Horse;featured?:boolean;selected?:boolean;onSelect?:(horse:Horse)=>void}) {
  return <article className="card stable-card"><RacingSummary horse={horse}/><div className="stable-card-body"><h2><Link to={href(horse)}>{horse.horse_name}</Link></h2><p className="muted small">{[horse.identity.age_sex || (horse.form?.age && horse.form?.sex ? horse.form.age+" · "+horse.form.sex : ""),horse.trainer_name].filter(Boolean).join(" · ") || "Connections unknown"}</p>
    {horse.archive && <p className="small muted">Historical archive · provisional identity</p>}
    {featured && horse.record && <><p className="stable-class">{horse.record.classification}</p><p>{horse.record.reason}</p>{horse.insights?.strengths.length?<p className="small">{horse.insights.strengths.slice(0,2).join(" · ")}</p>:null}<p className="small muted">{horse.insights?.weaknesses.length?horse.insights.weaknesses.join(" · "):horse.record.weakness}</p><p className="small">Recorded form {horse.record.recent.join(" – ") || "—"} · {horse.record.confidence} evidence</p><NextRace horse={horse}/></>}
    <div className="stable-controls"><Link to={href(horse)}>View profile →</Link>{onSelect && <button className="btn ghost small" onClick={()=>onSelect(horse)}>{selected?"Remove":"Compare"}</button>}</div>
  </div></article>;
}
function PredictionHistory({ predictions }: { predictions: LockedPrediction[] }) {
  const evaluated = predictions.filter(row => !row.scratched && !row.is_cancelled && row.finish_position !== null);
  const wins = evaluated.filter(row => row.finish_position === 1).length;
  const expectedWins = evaluated.reduce((total, row) => total + row.win_prob, 0);
  return (
    <section className="card">
      <h2>Locked prediction history</h2>
      {evaluated.length > 0 && <p className="small">
        Recorded wins {wins} of {evaluated.length} · Expected wins {expectedWins.toFixed(1)} from locked probabilities
      </p>}
      <p className="small muted">Up to 50 recent locked predictions.</p>
      <div className="stable-table">
        <table>
          <thead><tr><th>Race</th><th>Model</th><th>Rank</th><th>Win probability</th><th>Finish</th></tr></thead>
          <tbody>{predictions.map(row => (
            <tr key={row.race_id}>
              <td><Link to={"/race/" + encodeURIComponent(row.race_id)}>{row.race_date} · {row.track_id} R{row.race_number}</Link></td>
              <td>{row.model_version}</td><td>{row.rank}</td><td>{pct(row.win_prob)}</td>
              <td>{row.is_cancelled ? "Cancelled" : row.scratched ? "Scratched" : row.finish_position ?? "Pending"}</td>
            </tr>
          ))}</tbody>
        </table>
      </div>
    </section>
  );
}

function Profile({id}:{id:string}) {
  const {data:horse,error,reload}=useApi<Horse>("/api/stables/horse/"+encodeURIComponent(id));
  const [busy,setBusy]=useState(false),[saveError,setSaveError]=useState("");
  if(error)return <ErrorBox error={error}/>;if(!horse)return <Loading/>;
  const r=horse.record;
  return <><p className="crumb"><Link to="/stables">← The Stables</Link></p><div className="card stable-profile"><RacingSummary horse={horse}/><div><h1>{horse.horse_name}</h1>{horse.archive&&<p className="small muted">Historical archive · Identity awaiting corroboration</p>}<p className="muted">{horse.identity.age_sex || (horse.form?.age && horse.form?.sex ? horse.form.age+" · "+horse.form.sex : "Age and sex unknown")} · {horse.trainer_name || "Trainer unknown"}</p><button className="btn primary" disabled={busy} onClick={async()=>{setBusy(true);setSaveError("");try{await api("/api/stables/horse/"+encodeURIComponent(id)+"/favorite",{method:"POST",body:JSON.stringify({favorite:!horse.favorite})});reload();}catch(e){setSaveError(String(e));}finally{setBusy(false);}}}>{horse.favorite?"★ Remove from watchlist":"☆ Add to watchlist"}</button>{saveError&&<ErrorBox error={saveError}/>}</div></div>
    <section className="card"><h2>Rein Man’s Assessment</h2><p className="stable-class">{r?.classification} · {r?.confidence} evidence</p><p>{r?.reason}</p><p>{r?.weakness}</p>{horse.insights?.strengths.length?<><h3>Why I like this horse</h3><ul>{horse.insights.strengths.map(v=><li key={v}>{v}</li>)}</ul></>:null}{horse.insights?.weaknesses.length?<><h3>What concerns me</h3><ul>{horse.insights.weaknesses.map(v=><li key={v}>{v}</li>)}</ul></>:null}{horse.evidence?.length?<details><summary>Recorded model evidence</summary><ul>{horse.evidence.map((e,i)=><li key={i}>{e}</li>)}</ul></details>:null}</section>
    <section className="card"><h2>Upcoming race</h2><NextRace horse={horse}/></section>
    <div className="two-col"><section className="card"><h2>Biography</h2><dl className="stable-facts">{Object.entries({Trainer:horse.trainer_name,Jockey:horse.jockey_name,Owner:horse.identity.owner,Breeder:horse.identity.breeder,"Foaling date":horse.biography?.foaling_date,"Foaling year":horse.biography?.foaling_year,"Reported country":horse.form?.country||horse.biography?.reported_country,"Age / sex":horse.identity.age_sex}).map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v||"Unknown"}</dd></div>)}</dl>{horse.biography?.source&&<p className="small muted">Verified biography {horse.retrieved_at? "· "+horse.retrieved_at.slice(0,10):""} · <a href={horse.biography.source} target="_blank" rel="noreferrer">Wikidata source</a></p>}{horse.connections&&<details><summary>Recorded connection history</summary><p>Owners · {horse.connections.owners.join(", ")||"Unknown"}</p><p>Trainers · {horse.connections.trainers.join(", ")||"Unknown"}</p><p>Jockeys · {horse.connections.jockeys.join(", ")||"Unknown"}</p></details>}{horse.provenance&&Object.keys(horse.provenance).length>0&&<details><summary>Fact provenance</summary><ul>{Object.entries(horse.provenance).map(([k,v])=><li key={k}>{k} · {v.date} · {v.source}</li>)}</ul></details>}</section><section className="card"><h2>Pedigree</h2><div className="stable-pedigree"><strong>{horse.horse_name}</strong><div><span>Sire · {horse.sire||horse.form?.sire||horse.biography?.sire||"Unknown"}<small>Grandsire · {horse.biography?.sire_sire||"Unknown"}<br/>Granddam · {horse.biography?.sire_dam||"Unknown"}</small></span><span>Dam · {horse.dam||horse.form?.dam||horse.biography?.dam||"Unknown"}<small>Damsire · {horse.dam_sire||horse.biography?.dam_sire||"Unknown"}<br/>Granddam · {horse.biography?.dam_dam||"Unknown"}</small></span></div></div></section></div>
    <section className="card"><h2>Recorded career statistics</h2><div className="stable-stats">{Object.entries({Starts:r?.starts,Wins:r?.wins,Places:r?.places,Shows:r?.shows,"Win rate":r?.starts?Math.round(r.wins/r.starts*100)+"%":"—","Top three":r?.starts?Math.round((r.wins+r.places+r.shows)/r.starts*100)+"%":"—"}).map(([k,v])=><div key={k}><strong>{v??"—"}</strong><span>{k}</span></div>)}</div></section>
    {horse.form?.stats?.overall && <section className="card"><h2>Published career record</h2><p>FormFav · {horse.form.stats.overall.starts??"Unknown"} starts · {horse.form.stats.overall.wins??"Unknown"} wins · {horse.form.stats.overall.places??"Unknown"} reported places</p>{horse.form.careerPrizeMoney != null && <p>Career prize money (reported): {horse.form.careerPrizeMoney.toLocaleString()}</p>}</section>}
    <section className="card"><h2>Running style and behavior</h2>{horse.insights?.behavior.length?<ul>{horse.insights.behavior.map(v=><li key={v}>{v.replace("Horse profile · ","")}</li>)}</ul>:horse.tripHistory?.length ? null : <p>Awaiting documented race calls and trip observations.</p>}
      {horse.tripHistory?.length ? <details><summary>Recorded trip notes</summary><ul>
        {horse.tripHistory.map((trip) => <li key={trip.date + trip.track}>
          <span className="muted small">{trip.date} · {trip.track} · {trip.source}
            {trip.first_call != null && <> · first call {trip.first_call}</>} · finish {trip.finish}</span>
          <div>{trip.comment}</div>
        </li>)}
      </ul></details> : null}
    </section>
    <section className="card"><h2>Speed and development</h2>{horse.insights?.speed.length?<ul>{horse.insights.speed.map(v=><li key={v}>{v}</li>)}</ul>:horse.speedHistory?.length || horse.speedFigures?.length ? null : <p>Awaiting published speed figures or calculated racing figures.</p>}{horse.speedHistory?.length ? <div className="table-wrap"><table className="data compact">
      <thead><tr><th scope="col">Race date</th><th scope="col">Track</th><th scope="col" className="num">Speed figure</th><th scope="col">Source</th></tr></thead>
      <tbody>{horse.speedHistory.map((figure) => <tr key={figure.date + figure.track}><th scope="row">{figure.date}</th>
        <td>{figure.track}</td><td className="num">{figure.value}</td><td>{figure.source}</td></tr>)}</tbody>
    </table></div> : horse.speedFigures?.length ? <p>Recorded published figures · {horse.speedFigures.join(" · ")}</p> : null}</section>
    <section className="card"><h2>Racing preferences</h2><p className="small muted">Recorded top-three finishes by condition. Small samples are preliminary.</p>{Object.entries(horse.preferences||{}).map(([k,v])=><div className="stable-bar" key={k}><span>{k}</span><progress value={v.itm} max={v.starts}/><span>{v.itm}/{v.starts}</span></div>)}</section>
    <section className="card"><h2>Health and equipment intelligence</h2>{horse.news?.filter(n=>["health","equipment","scratch"].includes(n.kind)).length?<ul>{horse.news.filter(n=>["health","equipment","scratch"].includes(n.kind)).map((n,i)=><li key={i}>{n.title} · {n.published_at} · {n.source}</li>)}</ul>:<p>Awaiting documented health, scratch or equipment reports.</p>}<p className="small muted">Medication and equipment reports are recorded by race in the history below.</p></section>
    <section className="card"><h2>Race history</h2>{horse.history?.length?<div className="stable-table"><table><thead><tr>{["Date","Track","Race","Surface","Condition","Distance","Class","Purse","Post","Finish","Jockey","Trainer","Odds","Medication","Equipment"].map(k=><th key={k}>{k}</th>)}</tr></thead><tbody>{horse.history.map(h=><tr key={h.race_id}><td>{h.race_date}</td><td>{horse.archive?h.track_id:<Link to={"/race/"+encodeURIComponent(h.race_id)}>{h.track_id}</Link>}</td><td>{h.race_number}</td><td>{h.surface||"—"}</td><td>{h.track_condition||"—"}</td><td>{h.distance_yards?h.distance_yards/220+"f":"—"}</td><td>{h.race_class||"—"}</td><td>{h.purse!=null?"$"+h.purse.toLocaleString():"—"}</td><td>{h.post_position??"—"}</td><td>{h.scratched?"Scratched":h.finish_position??"—"}</td><td>{h.jockey_name||"—"}</td><td>{h.trainer_name||"—"}</td><td>{h.live_odds??"—"}</td><td>{h.medication||"Unknown"}</td><td>{h.equipment||"Unknown"}</td></tr>)}</tbody></table></div>:<p>Awaiting recorded races.</p>}</section>
    {horse.predictions?.length ? <PredictionHistory predictions={horse.predictions} /> : null}
    {horse.winnerRecords?.length?<section className="card"><h2>Winner archive observations</h2><p className="small muted">Winner records only. These observations do not establish total starts or win percentages.</p><ul>{horse.winnerRecords.map((w,i)=><li key={i}>{String(w.date)} · {String(w.track)} · Race {String(w.race_number)}</li>)}</ul></section>:null}
    <section className="card"><h2>Imported past performances</h2>{horse.pastPerformances?.length?<ul>{horse.pastPerformances.map((p,i)=><li key={i}>{String(p.date)} · {String(p.track)} · Finish {String(p.finish)} {p.comment ? " · "+String(p.comment):""}</li>)}</ul>:<p>No additional running lines recorded.</p>}</section>
    <section className="card"><h2>Workouts and training</h2>{horse.insights?.preparation.length?<ul>{horse.insights.preparation.map(v=><li key={v}>{v}</li>)}</ul>:null}{horse.workouts?.length?<ul>{horse.workouts.map((w,i)=><li key={i}>{[w.date,w.track,w.distance_yards?w.distance_yards+" yards":null,w.time?w.time+" sec":null,w.rank,w.bullet?"Bullet":null].filter(Boolean).map(String).join(" · ")}</li>)}</ul>:<p>Awaiting verified workouts.</p>}</section>
    <section className="card"><h2>News and intelligence</h2>{horse.news?.length?horse.news.map((n,i)=><article key={i}><h3><a href={/^https?:\/\//.test(n.url)?n.url:undefined} target="_blank" rel="noreferrer">{n.title}</a></h3><p className="small muted">{n.source} · {n.published_at} · Reported {n.kind}</p><p>{n.sentence}</p></article>):<p>Awaiting verified horse-specific reports.</p>}</section>
  </>;
}
function Compare({horse:data}:{horse:Horse}) {
  const horse=data;
  return <article className="card"><h2><Link to={href(horse)}>{horse.horse_name}</Link></h2>{data?.record?<><p>{data.record.starts} starts · {data.record.wins} wins</p><p>Form {data.record.recent.join(" – ")}</p><p>{data.record.reason}</p><p>Pedigree · {data.sire||data.form?.sire||"Unknown sire"} / {data.dam||data.form?.dam||"Unknown dam"}</p><p>Trainer · {data.trainer_name||"Unknown"}<br/>Jockey · {data.jockey_name||"Unknown"}</p>{Object.entries(data.preferences||{}).filter(([key])=>key.startsWith("Surface")||key.startsWith("Distance")).slice(0,8).map(([k,v])=><div className="stable-bar" key={k}><span>{k}</span><progress value={v.itm} max={v.starts}/><span>{v.itm}/{v.starts}</span></div>)}<NextRace horse={data}/></>:<Loading/>}</article>;
}
function ComparisonPanel({horses}:{horses:Horse[]}) {
  const params=new URLSearchParams();
  horses.forEach(h=>params.append("id",h.horse_id));
  const {data,error}=useApi<{horses:Horse[];headToHead:{horse_name:string;finish:number;date:string;track:string;race_id:string}[][]}>("/api/stables/compare?"+params);
  if(error)return <ErrorBox error={error}/>;
  if(!data)return <Loading/>;
  return <><div className="stable-grid">{data.horses.map(h=><Compare key={h.horse_id} horse={h}/>)}</div><section className="card"><h3>Head-to-head history</h3>{data.headToHead.length?<ul>{data.headToHead.map(g=><li key={g[0].race_id}>{g[0].date} · {g[0].track} · {g.map(h=>h.horse_name+" ("+h.finish+")").join(" · ")}</li>)}</ul>:<p>No shared recorded starts.</p>}</section></>;
}
function DirectoryPage() {
  const counts=useApi<{indexed:number;archive_keys:number;enriched:number}>("/api/stables/counts");
  const [scope,setScope]=useState("runners"),[performance,setPerformance]=useState("");
  const [surface,setSurface]=useState(""),[age,setAge]=useState(""),[sex,setSex]=useState("");
  const notifications=useApi<{event_id:string;horse_id:string;horse_name:string;title:string;date:string}[]>("/api/stables/notifications");
  const [q,setQ]=useState(""),[term,setTerm]=useState(""),[favorite,setFavorite]=useState(false),[upcoming,setUpcoming]=useState(false),[after,setAfter]=useState(""),[previous,setPrevious]=useState<string[]>([]),[selected,setSelected]=useState<Horse[]>([]);
  useEffect(()=>{const t=setTimeout(()=>{setTerm(q);setAfter("");setPrevious([])},300);return()=>clearTimeout(t)},[q]);
  const {data:featured,error:featureError}=useApi<Horse[]>("/api/stables/featured");
  const {data,error}=useApi<Directory>("/api/stables?"+new URLSearchParams({q:term,after,favorites:favorite?"1":"0",upcoming:upcoming?"1":"0",surface,age,sex,scope,performance}));
  const toggle=(horse:Horse)=>setSelected(old=>old.some(h=>h.horse_id===horse.horse_id)?old.filter(h=>h.horse_id!==horse.horse_id):old.length<4?[...old,horse]:old);
  const reset=()=>{setAfter("");setPrevious([])};
  return <><div className="stable-hero"><h1>The Stables</h1><p>Rein Man’s thoroughbred intelligence library.</p></div><h2>Rein Man’s Horses to Watch</h2>{featureError?<ErrorBox error={featureError}/>:featured?<div className="stable-grid featured">{featured.length?featured.map(h=><HorseCard key={h.horse_id} horse={h} featured/>):<p>Awaiting confirmed upcoming entries with predictions.</p>}</div>:<Loading/>}
  {selected.length>0&&<section><h2>Compare horses ({selected.length}/4)</h2><ComparisonPanel horses={selected}/><button className="btn ghost" onClick={()=>setSelected([])}>Clear comparison</button></section>}
  {notifications.data?.length? <section className="card"><h2>Watchlist updates</h2>{notifications.data.map(n=><div className="stable-controls" key={n.event_id}><span><Link to={"/stables/"+encodeURIComponent(n.horse_id)}>{n.horse_name}</Link> · {n.title} · {n.date}</span><button className="btn ghost small" onClick={async()=>{await api("/api/stables/notifications/read",{method:"POST",body:JSON.stringify({eventId:n.event_id})});notifications.reload()}}>Mark read</button></div>)}</section>:null}
  <h2>Horse directory</h2>{counts.data&&<p className="small muted">{counts.data.indexed.toLocaleString()} recorded horses · {counts.data.archive_keys.toLocaleString()} historical name keys · {counts.data.enriched.toLocaleString()} externally verified</p>}<div className="card stable-search"><select aria-label="Directory source" value={scope} onChange={e=>{setScope(e.target.value);reset()}}><option value="runners">Registered runner records</option><option value="archive">Historical archive</option></select><input aria-label="Search horses" placeholder="Horse, trainer, pedigree, track…" value={q} onChange={e=>setQ(e.target.value)}/><label><input type="checkbox" checked={favorite} onChange={e=>{setFavorite(e.target.checked);reset()}}/> Watchlist</label>{scope==="runners"&&<><label><input type="checkbox" checked={upcoming} onChange={e=>{setUpcoming(e.target.checked);reset()}}/> Upcoming races</label><select aria-label="Surface" value={surface} onChange={e=>{setSurface(e.target.value);reset()}}><option value="">All surfaces</option><option value="D">Dirt</option><option value="T">Turf</option><option value="S">Synthetic</option></select><select aria-label="Sex" value={sex} onChange={e=>{setSex(e.target.value);reset()}}><option value="">All sexes</option>{Object.entries({G:"Gelding",C:"Colt",F:"Filly",M:"Mare",H:"Horse",R:"Ridgling"}).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select><select aria-label="Career performance" value={performance} onChange={e=>{setPerformance(e.target.value);reset()}}><option value="">All performance</option><option value="winner">Recorded winner</option><option value="recent-itm">Top-three finish in last 30 days</option></select><input type="number" min="1" max="30" aria-label="Age" placeholder="Age" value={age} onChange={e=>{setAge(e.target.value);reset()}}/></>}</div>
  {error?<ErrorBox error={error}/>:data?<><div className="stable-grid">{data.horses.map(h=><HorseCard key={h.horse_id} horse={h} selected={selected.some(s=>s.horse_id===h.horse_id)} onSelect={toggle}/>)}{!data.horses.length&&<p>No matching horses.</p>}</div><div className="stable-controls"><button className="btn ghost" disabled={!previous.length} onClick={()=>{setAfter(previous[previous.length-1]||"");setPrevious(previous.slice(0,-1))}}>Previous</button><button className="btn primary" disabled={!data.after} onClick={()=>{setPrevious([...previous,after]);setAfter(data.after||"")}}>Next</button></div></>:<Loading/>}</>;
}
class StablesErrorBoundary extends Component<{children: ReactNode}, {failed:boolean}> {
  state = {failed:false};
  static getDerivedStateFromError() { return {failed:true}; }
  render() {
    if(this.state.failed) return <section className="card"><h1>The Stables</h1><p>Horse records could not be displayed. Please retry or return to the directory.</p><button className="btn primary" onClick={()=>this.setState({failed:false})}>Retry</button> <Link to="/">Return to Today</Link></section>;
    return this.props.children;
  }
}
export function Stables({id}:{id?:string}) { return <StablesErrorBoundary key={id??"directory"}>{id?<Profile key={id} id={id}/>:<DirectoryPage/>}</StablesErrorBoundary>; }
