// Settings → Storage & Infrastructure. Every number comes from /api/infra/status and is
// labelled with its source; anything not measured says so instead of showing a guess.
import { useState } from "react";
import { api, useApi } from "../lib";

interface Guard {
  paused: boolean; pauseReason: string | null; publicAccess: string; verifiedAt: string | null; verified: boolean;
  storedBytes: number; effective: { bytes: number; classA: number; classB: number };
  internal: { classA: number; classB: number };
  cloudflare: { bytes: number | null; classA: number | null; classB: number | null };
  limits: { bytes: number; classA: number; classB: number; verifyHours: number };
  percent: number; level: number;
}
interface Snapshot {
  day: string; d1_bytes: number | null; d1_rows_read: number | null; d1_rows_written: number | null;
  r2_stored_bytes: number | null; r2_class_a_30d: number | null; r2_class_b_30d: number | null;
}
interface Status {
  guard: Guard;
  d1: { bytes: number | null; engineRowsWrittenToday: number | null };
  limits: { key: string; value: number; note: string }[];
  archive: { documents: number; objects: number; logical_bytes: number; stored_bytes: number; verified: number | null;
    released: number | null; releasable: number | null; last_stored: string | null; last_verified: string | null } | null;
  documents: { status: string; n: number }[];
  records: Record<string, number> | null;
  lastTraining: string | null;
  warnings: { started_at: string; status: string; details: string }[];
  snapshots: Snapshot[];
  log: { id: number; at: string; action: string; document_id: number | null; detail: string }[];
  failedImports: { id: number; filename: string; error: string | null; uploaded_at: string }[];
  incompleteUploads: { id: number; filename: string; size_bytes: number; stored: number }[];
  bucketBound: boolean;
}

// Verified 2026-12-01 from Cloudflare's pricing pages (see docs/R2_ARCHIVE.md).
const FREE = { r2Bytes: 10e9, classA: 1_000_000, classB: 10_000_000, d1DbBytes: 500e6, d1RowsRead: 5_000_000, d1RowsWritten: 100_000 };
const PRICE = { gbMonth: 0.015, classA: 4.5, classB: 0.36 };

const fmtBytes = (n: number | null | undefined) => {
  if (n == null) return "Not measured";
  const units = ["B", "KB", "MB", "GB"];
  let v = n, i = 0;
  while (v >= 1000 && i < units.length - 1) { v /= 1000; i++; }
  return `${v.toFixed(i ? 1 : 0)} ${units[i]}`;
};
const fmtN = (n: number | null | undefined) => (n == null ? "Not measured" : n.toLocaleString());
const when = (s: string | null | undefined) => (s ? new Date(s).toLocaleString() : "Never");

function Meter({ label, used, cap, display, tip }: { label: string; used: number | null; cap: number; display: string; tip: string }) {
  const pct = used == null || cap <= 0 ? null : Math.min(100, (100 * used) / cap);
  const tone = pct == null ? "" : pct >= 90 ? "danger" : pct >= 75 ? "warn" : pct >= 50 ? "watch" : "";
  return (
    <div className="meter" title={tip}>
      <div className="meter-head"><span>{label}</span><span className="small">{display}</span></div>
      <div className={`meter-track ${tone}`} role="progressbar" aria-label={label}
        aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct == null ? undefined : Math.round(pct)}>
        <div className="meter-fill" style={{ width: `${pct ?? 0}%` }} />
      </div>
      <div className="small muted">{pct == null ? "Not measured yet" : `${pct.toFixed(pct < 1 ? 2 : 0)}% of safety limit`}</div>
    </div>
  );
}

function Sparkline({ points, label }: { points: (number | null)[]; label: string }) {
  const vals = points.filter((v): v is number => v != null);
  if (vals.length < 2) return <p className="small muted">{label}: not enough history yet ({vals.length} day{vals.length === 1 ? "" : "s"} measured).</p>;
  const max = Math.max(...vals), min = Math.min(...vals), span = max - min || 1;
  const d = vals.map((v, i) => `${i ? "L" : "M"}${(i / (vals.length - 1)) * 100},${28 - ((v - min) / span) * 26}`).join(" ");
  return (
    <figure className="spark">
      <svg viewBox="0 0 100 30" preserveAspectRatio="none" role="img" aria-label={`${label}, ${vals.length} days`}>
        <path d={d} fill="none" stroke="var(--green-700)" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
      </svg>
      <figcaption className="small muted">{label}: {fmtBytes(vals[0])} → {fmtBytes(vals[vals.length - 1])} over {vals.length} days</figcaption>
    </figure>
  );
}

function estimateCost(g: Guard): string {
  const { bytes, classA, classB } = g.cloudflare;
  if (!g.verified || bytes == null || classA == null || classB == null) return "Unavailable (no recent Cloudflare measurement)";
  const over = (used: number, free: number, unit: number) => Math.ceil(Math.max(0, used - free) / unit);
  const cost = over(bytes, FREE.r2Bytes, 1e9) * PRICE.gbMonth + over(classA, FREE.classA, 1e6) * PRICE.classA + over(classB, FREE.classB, 1e6) * PRICE.classB;
  return `$${cost.toFixed(2)} R2 estimate from measured 30-day usage (not a bill)`;
}

function untilLimit(snaps: Snapshot[], cap: number): string {
  const s = snaps.filter((x) => x.r2_stored_bytes != null).slice(0, 30).reverse();
  if (s.length < 7) return `Not enough history (${s.length} of 7 days measured)`;
  const perDay = ((s[s.length - 1].r2_stored_bytes ?? 0) - (s[0].r2_stored_bytes ?? 0)) / (s.length - 1);
  if (perDay <= 0) return "Storage is not growing";
  return `About ${Math.round((cap - (s[s.length - 1].r2_stored_bytes ?? 0)) / perDay).toLocaleString()} days at the recent rate`;
}

export default function Infrastructure() {
  const { data, error, reload } = useApi<Status>("/api/infra/status");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [showLog, setShowLog] = useState(false);

  async function act(path: string, confirmText?: string) {
    if (busy || (confirmText && !window.confirm(confirmText))) return;
    setBusy(true);
    setMessage("");
    try {
      const out = await api<Record<string, unknown>>(path, { method: "POST", body: "{}" });
      const facts = Object.entries(out).filter(([k, v]) => k !== "ok" && (typeof v === "number" || typeof v === "string"))
        .map(([k, v]) => `${k.replace(/([A-Z])/g, " $1").toLowerCase()}: ${typeof v === "number" ? v.toLocaleString() : v}`);
      setMessage(typeof out.message === "string" ? out.message : `Done.${facts.length ? ` ${facts.join(" · ")}` : ""}`);
      reload();
    } catch (e) {
      setMessage(e instanceof Error ? e.message : "Action failed");
    } finally {
      setBusy(false);
    }
  }

  if (error) return <section aria-labelledby="infra"><h2 id="infra">Storage &amp; Infrastructure</h2><p role="alert">{error}</p></section>;
  if (!data) return <section aria-labelledby="infra"><h2 id="infra">Storage &amp; Infrastructure</h2><p className="muted">Loading…</p></section>;
  const g = data.guard, latest = data.snapshots[0];
  const docs = Object.fromEntries(data.documents.map((d) => [d.status, d.n]));
  const importsPaused = data.limits.find((l) => l.key === "imports_paused")?.value === 1;
  const d1Cap = data.limits.find((l) => l.key === "d1_storage_bytes")?.value ?? FREE.d1DbBytes;
  const status = g.paused ? `Paused: ${g.pauseReason ?? "by the administrator"}`
    : g.publicAccess === "public" ? "Stopped: the bucket is publicly accessible"
    : !g.verified ? "Stopped: Cloudflare usage not verified recently (fails closed)"
    : g.level >= 50 ? `Active, warning: ${g.level}% level reached` : "Active, within safety limits";

  return (
    <section aria-labelledby="infra" className="infra">
      <div className="card-head"><h2 id="infra">Storage &amp; Infrastructure</h2>
        <button type="button" className="btn ghost small" onClick={reload}>Refresh</button></div>
      <p className="small muted">
        These protections are application-level. They stop Rein Man from starting R2 operations past the limits below;
        they are not a billing cap enforced by Cloudflare and cannot guarantee zero charges.
      </p>
      {message && <p role="status" className="small">{message}</p>}

      <article className="card">
        <h3>Free-tier safety status</h3>
        <p><strong className={g.paused || !g.verified || g.publicAccess === "public" ? "text-red" : ""}>{status}</strong></p>
        <p className="small muted">
          Last Cloudflare reconciliation: {when(g.verifiedAt)} (must be within {g.limits.verifyHours} h) ·
          Bucket public access: {g.publicAccess === "private" ? "confirmed off" : g.publicAccess === "public" ? "ON" : "not verified (token cannot read bucket settings)"} ·
          Archive binding: {data.bucketBound ? "present" : "missing"}
        </p>
        <p className="small">Estimated monthly infrastructure cost: {estimateCost(g)}</p>
      </article>

      <div className="two-col">
        <article className="card">
          <h3>Cloudflare R2 (private archive)</h3>
          <Meter label="Stored data" used={g.effective.bytes} cap={g.limits.bytes}
            display={`${fmtBytes(g.effective.bytes)} of ${fmtBytes(g.limits.bytes)}`}
            tip={`Larger of Rein Man's own count (${fmtBytes(g.storedBytes)}) and Cloudflare's account-wide measurement (${fmtBytes(g.cloudflare.bytes)}). Free allowance: 10 GB-month.`} />
          <Meter label="Class A operations (30 days)" used={g.effective.classA} cap={g.limits.classA}
            display={`${fmtN(g.effective.classA)} of ${fmtN(g.limits.classA)}`}
            tip={`Writes and lists. Reserved by Rein Man: ${fmtN(g.internal.classA)}; Cloudflare measured (account-wide): ${fmtN(g.cloudflare.classA)}. Free: 1,000,000/month.`} />
          <Meter label="Class B operations (30 days)" used={g.effective.classB} cap={g.limits.classB}
            display={`${fmtN(g.effective.classB)} of ${fmtN(g.limits.classB)}`}
            tip={`Reads. Reserved by Rein Man: ${fmtN(g.internal.classB)}; Cloudflare measured (account-wide): ${fmtN(g.cloudflare.classB)}. Free: 10,000,000/month.`} />
          <p className="small muted">Remaining before the storage safety limit: {fmtBytes(Math.max(0, g.limits.bytes - g.effective.bytes))}. {untilLimit(data.snapshots, g.limits.bytes)}.</p>
        </article>
        <article className="card">
          <h3>Cloudflare D1 (database)</h3>
          <Meter label="Database size" used={data.d1.bytes} cap={d1Cap}
            display={`${fmtBytes(data.d1.bytes)} of ${fmtBytes(d1Cap)}`}
            tip="Reported by D1 (size_after). The Workers Free per-database limit is 500 MB. Releasing archived originals reduced it from 211 MB to 130 MB on 2026-12-01." />
          <p className="small">Remaining before the safety value: {data.d1.bytes == null ? "Not measured" : fmtBytes(Math.max(0, d1Cap - data.d1.bytes))}</p>
          <p className="small">Rows read today (Cloudflare, account-wide): {latest && latest.day === new Date().toISOString().slice(0, 10) ? fmtN(latest.d1_rows_read) : "Not measured today"} of {FREE.d1RowsRead.toLocaleString()}</p>
          <p className="small">Rows written today (Cloudflare, account-wide): {latest && latest.day === new Date().toISOString().slice(0, 10) ? fmtN(latest.d1_rows_written) : "Not measured today"} of {FREE.d1RowsWritten.toLocaleString()}</p>
          <p className="small muted">Written by the engine today (D1 meta, measured): {fmtN(data.d1.engineRowsWrittenToday)}</p>
        </article>
      </div>

      <article className="card">
        <h3>Archive &amp; data</h3>
        <div className="stat-grid small">
          <div><strong>{fmtN(data.archive?.documents ?? 0)}</strong><span>documents archived</span></div>
          <div><strong>{fmtN(data.archive?.verified ?? 0)}</strong><span>verified by SHA-256 read-back</span></div>
          <div><strong>{fmtN(data.archive?.released ?? 0)}</strong><span>D1 copies released</span></div>
          <div><strong>{fmtN((data.archive?.documents ?? 0) - (data.archive?.objects ?? 0))}</strong><span>duplicate files stored once</span></div>
          <div><strong>{fmtBytes(Math.max(0, (data.archive?.logical_bytes ?? 0) - (data.archive?.stored_bytes ?? 0)))}</strong><span>saved by deduplication</span></div>
          <div><strong>{fmtN(data.records?.originals_in_d1)}</strong><span>originals still in D1</span></div>
          <div><strong>{fmtN(data.records?.races)}</strong><span>races</span></div>
          <div><strong>{fmtN(data.records?.historical_winners)}</strong><span>historical winner records</span></div>
        </div>
        <p className="small muted">
          Compression: originals are stored as uploaded (PDFs are already compressed); no compression savings are claimed.
          Last archive upload: {when(data.archive?.last_stored)} · Last verification: {when(data.archive?.last_verified)} ·
          Last model training event: {when(data.lastTraining)} · Database backups: Cloudflare D1 Time Travel (automatic, provider-managed); no separate R2 backup yet.
        </p>
        <Sparkline points={[...data.snapshots].reverse().map((s) => s.r2_stored_bytes)} label="R2 storage" />
        <Sparkline points={[...data.snapshots].reverse().map((s) => s.d1_bytes)} label="D1 size" />
      </article>

      <article className="card">
        <h3>Imports</h3>
        <p className="small">
          {importsPaused ? "Imports are paused." : "Imports are running."} Pending: {docs.pending ?? 0} · Waiting for a race: {docs.waiting ?? 0} ·
          Failed: {docs.error ?? 0} · Processed: {docs.processed ?? 0}
        </p>
        {data.incompleteUploads.length > 0 && (
          <details>
            <summary className="small text-red">
              {data.incompleteUploads.length} upload{data.incompleteUploads.length === 1 ? "" : "s"} never finished. Upload the same files again to complete them.
            </summary>
            <p className="small muted">
              The upload stopped before the original file was saved, so these are not shown on the Documents page or scanned.
              Uploading the identical file again finishes it under the same document number. Nothing here is deleted.
            </p>
            <ul className="small">{data.incompleteUploads.map((u) => (
              <li key={u.id}>{u.filename} ({fmtBytes(u.stored)} of {fmtBytes(u.size_bytes)} saved)</li>
            ))}</ul>
          </details>
        )}
        {data.failedImports.length > 0 && (
          <details><summary className="small">Review failed imports ({data.failedImports.length})</summary>
            <ul className="small">{data.failedImports.map((f) => <li key={f.id}>{f.filename}: {f.error ?? "unknown error"}</li>)}</ul>
          </details>
        )}
      </article>

      <article className="card">
        <h3>Administrator controls</h3>
        <div className="actions">
          {importsPaused
            ? <button type="button" className="btn ghost" disabled={busy} onClick={() => act("/api/infra/imports/resume")}>Resume imports</button>
            : <button type="button" className="btn ghost" disabled={busy} onClick={() => act("/api/infra/imports/pause", "Pause new uploads and document scans?")}>Pause imports</button>}
          {g.paused
            ? <button type="button" className="btn ghost" disabled={busy} onClick={() => act("/api/infra/r2/resume", "Resume R2 operations? Limits are not raised; if a limit is still exceeded, R2 pauses again.")}>Resume R2</button>
            : <button type="button" className="btn ghost" disabled={busy} onClick={() => act("/api/infra/r2/pause", "Pause all R2 operations?")}>Pause R2</button>}
          <button type="button" className="btn ghost" disabled={busy} onClick={() => act("/api/infra/archive/verify")}>Verify archive integrity (20 objects)</button>
          {(data.archive?.releasable ?? 0) > 0 ? (
            <button type="button" className="btn primary" disabled={busy} onClick={() => act("/api/infra/archive/release",
              `Remove D1 copies of up to 25 of the ${data.archive?.releasable} originals whose R2 copy was read back and matched its SHA-256? The R2 copy becomes the only original.`)}>
              Release verified D1 copies ({data.archive?.releasable} left)
            </button>
          ) : (
            <button type="button" className="btn primary" disabled>
              {(data.archive?.released ?? 0) > 0 ? `All released (${data.archive?.released} served from R2)` : "Nothing to release yet"}
            </button>
          )}
          <button type="button" className="btn ghost" onClick={() => setShowLog((v) => !v)}>{showLog ? "Hide" : "View"} migration history</button>
        </div>
        <details>
          <summary className="small">Free-tier protection settings</summary>
          <ul className="small">{data.limits.map((l) => <li key={l.key}><code>{l.key}</code>: {l.value.toLocaleString()} ({l.note})</li>)}</ul>
          <p className="small muted">Limits change only through a reviewed database migration; the app never raises them.</p>
        </details>
        {data.warnings.length > 0 && (
          <details><summary className="small">Recent guard events ({data.warnings.length})</summary>
            <ul className="small">{data.warnings.map((w, i) => <li key={i}>{when(w.started_at)}: {w.status} {w.details}</li>)}</ul>
          </details>
        )}
        {showLog && (
          <div className="table-wrap">
            <table className="small"><thead><tr><th>When</th><th>Action</th><th>Document</th><th>Detail</th></tr></thead>
              <tbody>{data.log.length ? data.log.map((l) => (
                <tr key={l.id}><td>{when(l.at)}</td><td>{l.action}</td><td>{l.document_id ?? "—"}</td><td>{l.detail}</td></tr>
              )) : <tr><td colSpan={4} className="muted">No archive activity yet.</td></tr>}</tbody></table>
          </div>
        )}
      </article>
    </section>
  );
}
