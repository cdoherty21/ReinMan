// Private R2 archive for original uploads, behind an application-level free-tier guard.
//
// The guard is NOT a provider billing cap. R2 bills usage beyond its free allowance once
// it is active; this code only refuses to start R2 operations that would pass the
// configured limits (infra_limits), counting account-wide usage measured by Cloudflare
// once a day (engine: `reinman r2-reconcile`). It fails closed: no recent measurement,
// a paused guard, or a bucket found public means no R2 operation at all.
import { OIDC_AUDIENCE, verifyGithubOidc } from "./oidc";

export interface ArchiveEnv {
  DB: D1Database;
  ARCHIVE?: R2Bucket;
  GITHUB_REPO?: string;
  REINMAN_EMAIL?: string;
  RESEND_API_KEY?: string;
  MAIL_FROM?: string;
}

type Json = (data: unknown, status?: number) => Response;
const NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')";
export const WARN_LEVELS = [50, 75, 90] as const;
const LIMIT = (key: string) => `(SELECT value FROM infra_limits WHERE key='${key}')`;

// Effective usage = the larger of what Rein Man reserved and what Cloudflare measured
// account-wide (plus what Rein Man reserved since that measurement).
const EFF_BYTES = "MAX(stored_bytes, COALESCE(cf_stored_bytes + stored_bytes - cf_mark_bytes, 0))";
const effOps = (col: "a" | "b", start: string) =>
  `MAX((SELECT COALESCE(SUM(class_${col}),0) FROM r2_daily WHERE day >= ${start}),
       COALESCE(cf_class_${col}_30d + total_${col} - cf_mark_${col}, 0))`;

export const objectKey = (sha256: string) => `originals/sha256/${sha256}`;
const utcDay = (d: Date) => d.toISOString().slice(0, 10);

export interface Op { a?: number; b?: number; bytes?: number }
export type Reservation = { ok: true } | { ok: false; reason: string; limit?: boolean };

export interface GuardStatus {
  paused: boolean;
  pauseReason: string | null;
  publicAccess: string;
  verifiedAt: string | null;
  verified: boolean;
  storedBytes: number;
  effective: { bytes: number; classA: number; classB: number };
  internal: { classA: number; classB: number };
  cloudflare: { bytes: number | null; classA: number | null; classB: number | null };
  limits: { bytes: number; classA: number; classB: number; verifyHours: number };
  percent: number;
  level: number;
  warnLevel: number;
}

export async function guardStatus(db: D1Database, now = new Date()): Promise<GuardStatus> {
  const start = `date('${utcDay(now)}','-29 days')`;
  const row = await db.prepare(
    `SELECT s.*, ${EFF_BYTES} AS eff_bytes, ${effOps("a", start)} AS eff_a, ${effOps("b", start)} AS eff_b,
       (SELECT COALESCE(SUM(class_a),0) FROM r2_daily WHERE day >= ${start}) AS int_a,
       (SELECT COALESCE(SUM(class_b),0) FROM r2_daily WHERE day >= ${start}) AS int_b,
       ${LIMIT("r2_storage_bytes")} AS l_bytes, ${LIMIT("r2_class_a_30d")} AS l_a,
       ${LIMIT("r2_class_b_30d")} AS l_b, ${LIMIT("r2_verify_max_age_hours")} AS l_hours
     FROM r2_state s WHERE id=1`,
  ).first<Record<string, number | string | null>>();
  if (!row) throw new Error("r2_state missing: apply migration 0106");
  const n = (v: unknown) => Number(v ?? 0);
  const limits = { bytes: n(row.l_bytes), classA: n(row.l_a), classB: n(row.l_b), verifyHours: n(row.l_hours) };
  const effective = { bytes: n(row.eff_bytes), classA: n(row.eff_a), classB: n(row.eff_b) };
  const pct = (used: number, cap: number) => (cap > 0 ? (100 * used) / cap : 100);
  const percent = Math.max(pct(effective.bytes, limits.bytes), pct(effective.classA, limits.classA), pct(effective.classB, limits.classB));
  const verifiedAt = (row.verified_at as string | null) ?? null;
  const verified = verifiedAt !== null && Date.parse(verifiedAt) >= now.getTime() - limits.verifyHours * 3_600_000;
  return {
    paused: n(row.paused) === 1,
    pauseReason: (row.pause_reason as string | null) ?? null,
    publicAccess: String(row.public_access ?? "unknown"),
    verifiedAt, verified,
    storedBytes: n(row.stored_bytes),
    effective,
    internal: { classA: n(row.int_a), classB: n(row.int_b) },
    cloudflare: {
      bytes: row.cf_stored_bytes == null ? null : n(row.cf_stored_bytes),
      classA: row.cf_class_a_30d == null ? null : n(row.cf_class_a_30d),
      classB: row.cf_class_b_30d == null ? null : n(row.cf_class_b_30d),
    },
    limits,
    percent,
    level: percent >= 100 ? 100 : [...WARN_LEVELS].reverse().find((l) => percent >= l) ?? 0,
    warnLevel: n(row.warn_level),
  };
}

function denial(s: GuardStatus, op: Op): Reservation {
  if (s.paused) return { ok: false, reason: `paused: ${s.pauseReason ?? "by the administrator"}` };
  if (s.publicAccess === "public") return { ok: false, reason: "the archive bucket was found publicly accessible" };
  if (!s.verified) return { ok: false, reason: "Cloudflare usage has not been verified recently (fail closed)" };
  if (s.effective.bytes + (op.bytes ?? 0) > s.limits.bytes) return { ok: false, reason: "storage safety limit reached", limit: true };
  if (s.effective.classA + (op.a ?? 0) > s.limits.classA) return { ok: false, reason: "Class A safety limit reached", limit: true };
  if (s.effective.classB + (op.b ?? 0) > s.limits.classB) return { ok: false, reason: "Class B safety limit reached", limit: true };
  return { ok: false, reason: "reservation conflict; not retried automatically" };
}

/** Atomically reserve R2 capacity before an operation. Every check and the increment are
 *  one UPDATE, so concurrent callers cannot both pass a limit. Reserved operations count
 *  even if the operation then fails (retries reserve again), so usage is never under-counted. */
export async function reserve(env: ArchiveEnv, op: Op, now = new Date()): Promise<Reservation> {
  const a = Math.max(0, op.a ?? 0), b = Math.max(0, op.b ?? 0), bytes = Math.max(0, op.bytes ?? 0);
  const day = utcDay(now), iso = now.toISOString(), token = crypto.randomUUID();
  const start = `date('${day}','-29 days')`;
  const db = env.DB;
  const results = await db.batch([
    db.prepare("INSERT INTO r2_daily (day) VALUES (?) ON CONFLICT(day) DO NOTHING").bind(day),
    db.prepare(
      `UPDATE r2_state SET total_a = total_a + ?1, total_b = total_b + ?2, stored_bytes = stored_bytes + ?3,
         last_token = ?4, updated_at = ?5
       WHERE id = 1 AND paused = 0 AND COALESCE(public_access, 'unknown') != 'public'
         AND verified_at IS NOT NULL
         AND verified_at >= strftime('%Y-%m-%dT%H:%M:%fZ', ?5, '-' || ${LIMIT("r2_verify_max_age_hours")} || ' hours')
         AND ${EFF_BYTES} + ?3 <= ${LIMIT("r2_storage_bytes")}
         AND ${effOps("a", start)} + ?1 <= ${LIMIT("r2_class_a_30d")}
         AND ${effOps("b", start)} + ?2 <= ${LIMIT("r2_class_b_30d")}`,
    ).bind(a, b, bytes, token, iso),
    db.prepare(
      `UPDATE r2_daily SET class_a = class_a + ?1, class_b = class_b + ?2
       WHERE day = ?3 AND (SELECT last_token FROM r2_state WHERE id = 1) = ?4`,
    ).bind(a, b, day, token),
  ]);
  if ((results[1].meta.changes ?? 0) === 1) return { ok: true };
  const s = await guardStatus(db, now);
  const out = denial(s, op);
  if (out.ok === false && out.limit) await pause(env, out.reason, now);
  return out;
}

/** Give back stored bytes for a put that certainly stored nothing (operations stay counted). */
async function releaseBytes(db: D1Database, bytes: number) {
  await db.prepare("UPDATE r2_state SET stored_bytes = MAX(0, stored_bytes - ?) WHERE id = 1").bind(bytes).run();
}

async function notify(env: ArchiveEnv, subject: string, text: string) {
  if (!env.RESEND_API_KEY || !env.REINMAN_EMAIL) return false;
  try {
    const r = await fetch("https://api.resend.com/emails", {
      method: "POST",
      headers: { Authorization: `Bearer ${env.RESEND_API_KEY}`, "Content-Type": "application/json" },
      body: JSON.stringify({ from: env.MAIL_FROM || "Rein Man <onboarding@resend.dev>", to: [env.REINMAN_EMAIL.trim()], subject, text }),
    });
    return r.ok;
  } catch {
    return false;
  }
}

/** Pause all R2 operations. Only the administrator resumes; limits are never raised here. */
export async function pause(env: ArchiveEnv, reason: string, now = new Date()) {
  const changed = await env.DB.prepare(
    "UPDATE r2_state SET paused = 1, pause_reason = ?, updated_at = ? WHERE id = 1 AND paused = 0 RETURNING id",
  ).bind(reason.slice(0, 300), now.toISOString()).first();
  if (!changed) return;
  await env.DB.prepare(`INSERT INTO job_runs (job, finished_at, status, details) VALUES ('r2_guard', ${NOW}, 'paused', ?)`)
    .bind(JSON.stringify({ reason })).run();
  await notify(env, "Rein Man paused its R2 archive",
    `R2 operations were paused: ${reason}.\n\nExisting data is unchanged and the website keeps running; new uploads stay in D1.\n` +
    "To resume, review Settings > Storage & Infrastructure. Resuming does not raise any limit.");
}

/** Record a warning the first time usage crosses 50%, 75% or 90%. One row per crossing. */
export async function checkWarnings(env: ArchiveEnv, now = new Date()): Promise<number> {
  const s = await guardStatus(env.DB, now);
  if (s.level === s.warnLevel) return s.level;
  await env.DB.prepare("UPDATE r2_state SET warn_level = ? WHERE id = 1").bind(s.level).run();
  if (s.level > s.warnLevel) {
    await env.DB.prepare(`INSERT INTO job_runs (job, finished_at, status, details) VALUES ('r2_guard', ${NOW}, 'warning', ?)`)
      .bind(JSON.stringify({ level: s.level, percent: Math.round(s.percent * 10) / 10, effective: s.effective, limits: s.limits })).run();
    if (s.level >= 75)
      await notify(env, `Rein Man R2 usage at ${Math.floor(s.percent)}% of its safety limit`,
        "See Settings > Storage & Infrastructure. Operations stop automatically at 100% of the configured safety limit.");
  }
  return s.level;
}

// ------------------------------------------------------------------ storage abstraction

/** A document's original file, wherever it is stored: D1 chunks first, then R2. */
export async function readOriginal(env: ArchiveEnv, id: number, archiveOnly = false):
  Promise<{ source: "d1"; bytes: Uint8Array<ArrayBuffer>[] } | { source: "r2"; body: ReadableStream; size: number } | { source: "none" } | { source: "unavailable"; reason: string }> {
  const bytes: Uint8Array<ArrayBuffer>[] = [];
  for (let start = 0; !archiveOnly; start += 4) {
    const rows = await env.DB.prepare("SELECT bytes FROM document_file_chunks WHERE document_id=? AND seq>=? ORDER BY seq LIMIT 4")
      .bind(id, start).all<{ bytes: number[] | ArrayBuffer }>();
    const list = rows.results ?? [];
    bytes.push(...list.map((r) => (r.bytes instanceof ArrayBuffer ? new Uint8Array(r.bytes) : Uint8Array.from(r.bytes))));
    if (list.length < 4) break;
  }
  if (bytes.length) return { source: "d1", bytes };
  const obj = await env.DB.prepare("SELECT object_key FROM archive_objects WHERE document_id=?").bind(id).first<{ object_key: string }>();
  if (!obj) return { source: "none" };
  if (!env.ARCHIVE) return { source: "unavailable", reason: "archive binding missing" };
  const r = await reserve(env, { b: 1 });
  if (!r.ok) return { source: "unavailable", reason: r.reason };
  const got = await env.ARCHIVE.get(obj.object_key);
  if (!got) return { source: "unavailable", reason: "archived object not found" };
  return { source: "r2", body: got.body, size: got.size };
}

export async function isPdf(env: ArchiveEnv, id: number): Promise<boolean> {
  const row = await env.DB.prepare(
    `SELECT COALESCE((SELECT hex(substr(bytes,1,5)) = '255044462D' FROM document_file_chunks WHERE document_id=? AND seq=0),
       (SELECT 1 FROM archive_objects a JOIN documents d ON d.id=a.document_id
        WHERE a.document_id=? AND (lower(d.mime)='application/pdf' OR lower(d.filename) LIKE '%.pdf'))) AS pdf`,
  ).bind(id, id).first<{ pdf: number | null }>();
  return row?.pdf === 1;
}

export async function hasOriginal(env: ArchiveEnv, id: number): Promise<boolean> {
  const row = await env.DB.prepare(
    "SELECT EXISTS(SELECT 1 FROM document_file_chunks WHERE document_id=? AND seq=0) OR EXISTS(SELECT 1 FROM archive_objects WHERE document_id=?) AS has",
  ).bind(id, id).first<{ has: number }>();
  return row?.has === 1;
}

// ------------------------------------------------------------------ internal (engine) routes

async function oidcOk(req: Request, env: ArchiveEnv, verify: typeof verifyGithubOidc): Promise<boolean> {
  const auth = req.headers.get("Authorization") ?? "";
  if (!auth.startsWith("Bearer ") || !env.GITHUB_REPO) return false;
  try {
    return (await verify(auth.slice(7), { repo: env.GITHUB_REPO })) !== null;
  } catch (error) {
    console.error("OIDC verification failed", error);
    return false;
  }
}

async function log(db: D1Database, action: string, documentId: number | null, detail: unknown) {
  await db.prepare("INSERT INTO archive_log (action, document_id, detail) VALUES (?, ?, ?)")
    .bind(action, documentId, typeof detail === "string" ? detail : JSON.stringify(detail)).run();
}

/** /api/archive/internal/*: only GitHub Actions OIDC tokens for this repository on main. */
export async function internalRoutes(req: Request, env: ArchiveEnv, url: URL, json: Json,
  verify: typeof verifyGithubOidc = verifyGithubOidc): Promise<Response> {
  if (!(await oidcOk(req, env, verify))) return json({ error: "unauthorized" }, 401);
  if (!env.ARCHIVE) return json({ error: "archive binding missing" }, 503);
  const m = url.pathname.match(/^\/api\/archive\/internal\/(original|verified)\/(\d+)$/);
  if (!m) return json({ error: "not found" }, 404);
  const id = Number(m[2]);
  const doc = await env.DB.prepare("SELECT id, filename, mime FROM documents WHERE id=?").bind(id)
    .first<{ id: number; filename: string; mime: string | null }>();
  if (!doc) return json({ error: "document not found" }, 404);

  if (m[1] === "original" && req.method === "GET") {
    // ?from=archive reads the R2 copy even while D1 still holds one (verification read-back).
    const got = await readOriginal(env, id, url.searchParams.get("from") === "archive");
    if (got.source === "d1") return new Response(new Blob(got.bytes), { headers: { "X-Reinman-Source": "d1" } });
    if (got.source === "r2") return new Response(got.body, { headers: { "X-Reinman-Source": "r2", "Content-Length": String(got.size) } });
    if (got.source === "none") return json({ error: "no original stored" }, 404);
    return json({ error: got.reason }, 503);
  }

  if (m[1] === "original" && req.method === "PUT") {
    const sha = (req.headers.get("X-Content-SHA256") ?? "").toLowerCase();
    const size = Number(req.headers.get("Content-Length"));
    if (!/^[0-9a-f]{64}$/.test(sha) || !Number.isSafeInteger(size) || size <= 0 || size > 95 * 1024 * 1024)
      return json({ error: "SHA-256 and Content-Length are required (max 95 MB)" }, 400);
    const existing = await env.DB.prepare("SELECT sha256 FROM archive_objects WHERE document_id=?").bind(id).first<{ sha256: string }>();
    if (existing) {
      return existing.sha256 === sha ? json({ ok: true, duplicate: "already archived" })
        : json({ error: "document already archived with a different checksum" }, 409);
    }
    const key = objectKey(sha);
    // Content-addressed: an identical file already archived (and verified) is shared, no new object.
    const shared = await env.DB.prepare("SELECT bytes FROM archive_objects WHERE object_key=? AND verified_at IS NOT NULL LIMIT 1")
      .bind(key).first<{ bytes: number }>();
    if (shared && shared.bytes === size) {
      await env.DB.prepare(
        `INSERT INTO archive_objects (document_id, object_key, sha256, bytes, stored_at, verified_at) VALUES (?,?,?,?,${NOW},NULL)`,
      ).bind(id, key, sha, size).run();
      await log(env.DB, "deduplicated", id, { key });
      return json({ ok: true, duplicate: "identical file already archived" }, 201);
    }
    const r = await reserve(env, { a: 1, bytes: size });
    if (!r.ok) return json({ error: r.reason, guard: true }, 503);
    try {
      await env.ARCHIVE.put(key, req.body, {
        sha256: sha, // R2 rejects the upload if the bytes do not match this checksum
        httpMetadata: { contentType: doc.mime || "application/octet-stream" },
        customMetadata: { document_id: String(id), filename: doc.filename.slice(0, 200) },
      });
    } catch (error) {
      await releaseBytes(env.DB, size);
      await log(env.DB, "upload_failed", id, String(error).slice(0, 300));
      return json({ error: "upload rejected by R2 (checksum or transfer error)" }, 502);
    }
    await env.DB.prepare(
      `INSERT INTO archive_objects (document_id, object_key, sha256, bytes, stored_at) VALUES (?,?,?,?,${NOW})`,
    ).bind(id, key, sha, size).run();
    await log(env.DB, "uploaded", id, { key, bytes: size });
    await checkWarnings(env);
    return json({ ok: true }, 201);
  }

  if (m[1] === "verified" && req.method === "POST") {
    const body = (await req.json().catch(() => ({}))) as { sha256?: string };
    const row = await env.DB.prepare(
      `UPDATE archive_objects SET verified_at = ${NOW} WHERE document_id=? AND sha256=? AND verified_at IS NULL RETURNING document_id`,
    ).bind(id, String(body.sha256 ?? "").toLowerCase()).first();
    if (row) await log(env.DB, "verified", id, "read back from R2; SHA-256 matched");
    return json({ ok: Boolean(row) }, row ? 200 : 409);
  }
  return json({ error: "method not allowed" }, 405);
}

// ------------------------------------------------------------------ dashboard + admin

export async function d1Size(db: D1Database): Promise<number | null> {
  const r = await db.prepare("SELECT 1").run();
  const size = (r.meta as { size_after?: number }).size_after;
  return typeof size === "number" ? size : null;
}

export async function infraStatus(env: ArchiveEnv): Promise<Record<string, unknown>> {
  const db = env.DB;
  const one = async <T>(sql: string) => (await db.prepare(sql).first<T>()) ?? null;
  const many = async <T>(sql: string) => (await db.prepare(sql).all<T>()).results ?? [];
  const [guard, size, limits, archive, docs, records, lastTraining, warnings, snapshots, log, failed, partial, engineWrites] = await Promise.all([
    guardStatus(db),
    d1Size(db),
    many<{ key: string; value: number; note: string }>("SELECT key, value, note FROM infra_limits ORDER BY key"),
    one(`SELECT COUNT(*) AS documents, COUNT(DISTINCT object_key) AS objects,
           COALESCE(SUM(bytes),0) AS logical_bytes,
           (SELECT COALESCE(SUM(b),0) FROM (SELECT MAX(bytes) AS b FROM archive_objects GROUP BY object_key)) AS stored_bytes,
           SUM(verified_at IS NOT NULL) AS verified, SUM(d1_released_at IS NOT NULL) AS released,
           (SELECT COUNT(*) FROM archive_objects a WHERE a.verified_at IS NOT NULL AND a.d1_released_at IS NULL
              AND EXISTS (SELECT 1 FROM document_file_chunks c WHERE c.document_id=a.document_id)) AS releasable,
           MAX(stored_at) AS last_stored, MAX(verified_at) AS last_verified FROM archive_objects`),
    many<{ status: string; n: number }>("SELECT status, COUNT(*) AS n FROM documents GROUP BY status"),
    one(`SELECT (SELECT COUNT(*) FROM races) AS races, (SELECT COUNT(*) FROM results) AS results,
           (SELECT COUNT(*) FROM historical_winners) AS historical_winners, (SELECT COUNT(*) FROM chart_lines) AS chart_lines,
           (SELECT COUNT(*) FROM predictions) AS predictions, (SELECT COUNT(*) FROM documents) AS documents,
           (SELECT COUNT(DISTINCT document_id) FROM document_file_chunks) AS originals_in_d1`),
    one("SELECT MAX(at) AS at FROM model_events"),
    many("SELECT started_at, status, details FROM job_runs WHERE job='r2_guard' ORDER BY id DESC LIMIT 10"),
    many("SELECT * FROM infra_snapshots ORDER BY day DESC LIMIT 60"),
    many("SELECT id, at, action, document_id, detail FROM archive_log ORDER BY id DESC LIMIT 100"),
    many("SELECT id, filename, error, uploaded_at FROM documents WHERE status='error' ORDER BY id DESC LIMIT 25"),
    many(`SELECT d.id, d.filename, d.size_bytes, COALESCE(SUM(length(c.bytes)),0) AS stored
          FROM documents d LEFT JOIN document_file_chunks c ON c.document_id=d.id
          WHERE d.status='uploading' GROUP BY d.id`),
    one(`SELECT COALESCE(SUM(rows_written),0) AS rows FROM job_runs WHERE started_at >= strftime('%Y-%m-%d','now')`),
  ]);
  return {
    guard, d1: { bytes: size, engineRowsWrittenToday: (engineWrites as { rows: number } | null)?.rows ?? null },
    limits, archive, documents: docs, records, lastTraining: (lastTraining as { at: string } | null)?.at ?? null,
    warnings, snapshots, log, failedImports: failed, incompleteUploads: partial,
    bucketBound: Boolean(env.ARCHIVE),
  };
}

/** Admin routes under /api/infra/*. The caller has already checked the session. */
export async function adminRoutes(req: Request, env: ArchiveEnv, url: URL, json: Json, readOnly: boolean): Promise<Response> {
  const p = url.pathname;
  if (req.method === "GET" && p === "/api/infra/status") return json(await infraStatus(env));
  if (req.method !== "POST") return json({ error: "not found" }, 404);
  if (readOnly) return json({ error: "Private sign-in required" }, 403);
  const now = new Date().toISOString();
  if (p === "/api/infra/r2/pause") {
    await pause(env, "paused by the administrator");
    return json({ ok: true });
  }
  if (p === "/api/infra/r2/resume") {
    // Resuming never raises a limit; a limit still exceeded pauses again on the next operation.
    await env.DB.prepare("UPDATE r2_state SET paused = 0, pause_reason = NULL, updated_at = ? WHERE id = 1").bind(now).run();
    await env.DB.prepare(`INSERT INTO job_runs (job, finished_at, status, details) VALUES ('r2_guard', ${NOW}, 'resumed', '{}')`).run();
    return json({ ok: true, guard: await guardStatus(env.DB) });
  }
  if (p === "/api/infra/imports/pause" || p === "/api/infra/imports/resume") {
    await env.DB.prepare("UPDATE infra_limits SET value = ? WHERE key = 'imports_paused'").bind(p.endsWith("pause") ? 1 : 0).run();
    return json({ ok: true });
  }
  if (p === "/api/infra/archive/verify") {
    // Metadata check (HEAD: one Class B each): object present, size and stored SHA-256 match.
    if (!env.ARCHIVE) return json({ error: "archive binding missing" }, 503);
    const rows = (await env.DB.prepare(
      "SELECT document_id, object_key, sha256, bytes FROM archive_objects ORDER BY RANDOM() LIMIT 20",
    ).all<{ document_id: number; object_key: string; sha256: string; bytes: number }>()).results ?? [];
    const out = { checked: 0, ok: 0, problems: [] as unknown[], stopped: null as string | null };
    for (const row of rows) {
      const r = await reserve(env, { b: 1 });
      if (!r.ok) { out.stopped = r.reason; break; }
      const head = await env.ARCHIVE.head(row.object_key);
      out.checked++;
      const sha = head?.checksums.sha256 ? [...new Uint8Array(head.checksums.sha256)].map((x) => x.toString(16).padStart(2, "0")).join("") : null;
      if (head && head.size === row.bytes && sha === row.sha256) out.ok++;
      else out.problems.push({ document_id: row.document_id, present: Boolean(head), size: head?.size ?? null, sha256_match: sha === row.sha256 });
    }
    await log(env.DB, "integrity_check", null, out);
    return json(out);
  }
  if (p === "/api/infra/archive/release") {
    // Release D1 copies only for originals read back from R2 with a matching SHA-256.
    // Deleted rows free pages for reuse; D1's reported file size may not shrink (no VACUUM).
    const docs = (await env.DB.prepare(
      `SELECT a.document_id FROM archive_objects a WHERE a.verified_at IS NOT NULL AND a.d1_released_at IS NULL
         AND EXISTS (SELECT 1 FROM document_file_chunks c WHERE c.document_id=a.document_id) LIMIT 25`,
    ).all<{ document_id: number }>()).results ?? [];
    for (const { document_id } of docs) {
      await env.DB.batch([
        env.DB.prepare("DELETE FROM document_file_chunks WHERE document_id=?").bind(document_id),
        env.DB.prepare(`UPDATE archive_objects SET d1_released_at=${NOW} WHERE document_id=?`).bind(document_id),
        env.DB.prepare("INSERT INTO archive_log (action, document_id, detail) VALUES ('d1_released', ?, 'verified R2 copy is now the original')").bind(document_id),
      ]);
    }
    const left = await env.DB.prepare(
      `SELECT COUNT(*) AS n FROM archive_objects a WHERE a.verified_at IS NOT NULL AND a.d1_released_at IS NULL
         AND EXISTS (SELECT 1 FROM document_file_chunks c WHERE c.document_id=a.document_id)`,
    ).first<{ n: number }>();
    const remaining = left?.n ?? 0;
    const message = docs.length === 0
      ? "Nothing left to release: every verified original is already served from R2."
      : remaining === 0 ? `Released ${docs.length}. All verified originals are now served from R2.`
      : `Released ${docs.length}. ${remaining} left; press again to continue.`;
    return json({ released: docs.length, remaining, d1Bytes: await d1Size(env.DB), message });
  }
  return json({ error: "not found" }, 404);
}

export async function importsPaused(db: D1Database): Promise<boolean> {
  try {
    const r = await db.prepare("SELECT value FROM infra_limits WHERE key='imports_paused'").first<{ value: number }>();
    return r?.value === 1;
  } catch {
    return false; // before migration 0106
  }
}

export { OIDC_AUDIENCE };
