/// <reference types="node" />
import { createHash, generateKeyPairSync, createSign } from "node:crypto";
import { describe, expect, it } from "vitest";
import { checkWarnings, guardStatus, internalRoutes, readOriginal, reserve, adminRoutes, objectKey } from "./archive";
import { d1, FakeR2, migratedSqlite } from "./d1shim";
import { OIDC_AUDIENCE, verifyGithubOidc } from "./oidc";
import worker from "./index";

const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });
const NOW = new Date("2026-12-01T12:00:00Z");

function setup(limits: Partial<Record<string, number>> = {}, verified: string | null = "2026-12-01T06:00:00.000Z") {
  const sqlite = migratedSqlite();
  for (const [k, v] of Object.entries(limits)) sqlite.prepare("UPDATE infra_limits SET value=? WHERE key=?").run(v!, k);
  sqlite.prepare("UPDATE r2_state SET verified_at=?, public_access='private' WHERE id=1").run(verified);
  const env = { DB: d1(sqlite), ARCHIVE: new FakeR2() as unknown as R2Bucket, GITHUB_REPO: "cdoherty21/ReinMan" };
  return { sqlite, env, r2: env.ARCHIVE as unknown as FakeR2 };
}

describe("free-tier guard", () => {
  it("fails closed until Cloudflare usage has been reconciled, and when it goes stale", async () => {
    const never = setup({}, null);
    expect(await reserve(never.env, { a: 1 }, NOW)).toMatchObject({ ok: false, reason: expect.stringContaining("fail closed") });
    const stale = setup({}, "2026-11-29T11:00:00.000Z"); // 49 hours before NOW
    expect((await reserve(stale.env, { a: 1 }, NOW)).ok).toBe(false);
    const fresh = setup();
    expect(await reserve(fresh.env, { a: 1, b: 2, bytes: 10 }, NOW)).toEqual({ ok: true });
    const s = await guardStatus(fresh.env.DB, NOW);
    expect(s.internal).toEqual({ classA: 1, classB: 2 });
    expect(s.storedBytes).toBe(10);
    // Denied reservations count nothing.
    expect((await guardStatus(never.env.DB, NOW)).internal).toEqual({ classA: 0, classB: 0 });
  });

  it("stops exactly at the limit under concurrent requests, pauses, and never raises the limit", async () => {
    const { env, sqlite } = setup({ r2_class_a_30d: 10 });
    const results = await Promise.all(Array.from({ length: 25 }, () => reserve(env, { a: 1 }, NOW)));
    expect(results.filter((r) => r.ok)).toHaveLength(10);
    const s = await guardStatus(env.DB, NOW);
    expect(s.effective.classA).toBe(10);
    expect(s.paused).toBe(true);
    expect(s.pauseReason).toContain("Class A");
    expect(sqlite.prepare("SELECT COUNT(*) AS n FROM job_runs WHERE job='r2_guard' AND status='paused'").get()).toEqual({ n: 1 });
    // Paused: even an operation that would fit is refused.
    expect((await reserve(env, { b: 1 }, NOW)).ok).toBe(false);
    // Resume does not change limits; the next Class A operation is refused and pauses again.
    await adminRoutes(new Request("https://x/api/infra/r2/resume", { method: "POST" }), env, new URL("https://x/api/infra/r2/resume"), json, false);
    expect(sqlite.prepare("SELECT value FROM infra_limits WHERE key='r2_class_a_30d'").get()).toEqual({ value: 10 });
    expect((await reserve(env, { a: 1 }, NOW)).ok).toBe(false);
    expect((await guardStatus(env.DB, NOW)).paused).toBe(true);
  });

  it("enforces storage and Class B limits, counting bytes before the write", async () => {
    const { env } = setup({ r2_storage_bytes: 100, r2_class_b_30d: 3 });
    expect((await reserve(env, { a: 1, bytes: 60 }, NOW)).ok).toBe(true);
    expect(await reserve(env, { a: 1, bytes: 41 }, NOW)).toMatchObject({ ok: false, reason: "storage safety limit reached" });
    const b = setup({ r2_class_b_30d: 3 });
    for (let i = 0; i < 3; i++) expect((await reserve(b.env, { b: 1 }, NOW)).ok).toBe(true);
    expect(await reserve(b.env, { b: 1 }, NOW)).toMatchObject({ ok: false, reason: "Class B safety limit reached" });
  });

  it("uses a rolling 30-day window, so old days drop out whatever the billing day is", async () => {
    const { env, sqlite } = setup({ r2_class_a_30d: 5 });
    sqlite.prepare("INSERT INTO r2_daily (day, class_a) VALUES ('2026-11-01', 5)").run(); // 30 days before NOW
    expect((await reserve(env, { a: 5 }, NOW)).ok).toBe(true);
    sqlite.prepare("UPDATE r2_state SET paused=0").run();
    sqlite.prepare("INSERT INTO r2_daily (day, class_a) VALUES ('2026-11-02', 1)").run(); // inside the window
    expect((await reserve(env, { a: 1 }, NOW)).ok).toBe(false);
  });

  it("counts account-wide usage measured by Cloudflare, plus what was reserved since", async () => {
    const { env, sqlite } = setup({ r2_class_a_30d: 1000 });
    // Another bucket on the account used 995 Class A operations this window.
    sqlite.prepare("UPDATE r2_state SET cf_class_a_30d=995, cf_mark_a=0, cf_class_b_30d=0, cf_mark_b=0, cf_stored_bytes=0, cf_mark_bytes=0").run();
    for (let i = 0; i < 5; i++) expect((await reserve(env, { a: 1 }, NOW)).ok).toBe(true);
    expect((await reserve(env, { a: 1 }, NOW)).ok).toBe(false);
    expect((await guardStatus(env.DB, NOW)).effective.classA).toBe(1000);
  });

  it("refuses everything when the bucket is found public", async () => {
    const { env, sqlite } = setup();
    sqlite.prepare("UPDATE r2_state SET public_access='public'").run();
    expect(await reserve(env, { b: 1 }, NOW)).toMatchObject({ ok: false, reason: expect.stringContaining("public") });
  });

  it("warns once at 50%, 75% and 90%", async () => {
    const { env, sqlite } = setup({ r2_class_a_30d: 100 });
    for (const target of [49, 50, 60, 75, 80, 90, 95]) {
      const used = (await guardStatus(env.DB, NOW)).internal.classA;
      if (target > used) expect((await reserve(env, { a: target - used }, NOW)).ok).toBe(true);
      await checkWarnings(env, NOW);
    }
    const levels = sqlite.prepare("SELECT details FROM job_runs WHERE job='r2_guard' AND status='warning' ORDER BY id").all()
      .map((r) => JSON.parse(String((r as { details: string }).details)).level);
    expect(levels).toEqual([50, 75, 90]);
  });
});

// ------------------------------------------------------------------ OIDC
const { privateKey, publicKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
const jwk = { ...(publicKey.export({ format: "jwk" }) as JsonWebKey), kid: "k1" };
function token(claims: Record<string, unknown>) {
  const enc = (o: unknown) => Buffer.from(JSON.stringify(o)).toString("base64url");
  const body = `${enc({ alg: "RS256", kid: "k1", typ: "JWT" })}.${enc(claims)}`;
  return `${body}.${createSign("RSA-SHA256").update(body).sign(privateKey).toString("base64url")}`;
}
const good = () => ({
  iss: "https://token.actions.githubusercontent.com", aud: OIDC_AUDIENCE, repository: "cdoherty21/ReinMan",
  ref: "refs/heads/main", exp: Math.floor(Date.now() / 1000) + 300, nbf: Math.floor(Date.now() / 1000) - 5,
});
const verify: typeof verifyGithubOidc = (t, o) => verifyGithubOidc(t, { ...o, jwks: [jwk] });

describe("GitHub OIDC", () => {
  it("accepts only this repository's main-branch tokens for the archive audience", async () => {
    const opts = { repo: "cdoherty21/ReinMan", jwks: [jwk] };
    expect(await verifyGithubOidc(token(good()), opts)).not.toBeNull();
    for (const bad of [{ repository: "someone/ReinMan" }, { ref: "refs/pull/1/merge" }, { aud: "other" },
      { exp: Math.floor(Date.now() / 1000) - 120 }, { iss: "https://evil.example" }])
      expect(await verifyGithubOidc(token({ ...good(), ...bad }), opts)).toBeNull();
    const t = token(good());
    expect(await verifyGithubOidc(t.slice(0, -4) + "AAAA", opts)).toBeNull();
  });
});

// ------------------------------------------------------------------ archive flow
describe("archive", () => {
  const file = new TextEncoder().encode("%PDF-1.7 original program bytes");
  const sha = createHash("sha256").update(file).digest("hex");
  function withDoc() {
    const t = setup();
    t.sqlite.exec(`INSERT INTO documents (id, filename, mime, size_bytes, chars, status) VALUES
      (1,'card.pdf','application/pdf',${file.byteLength},4,'processed'), (2,'copy.pdf','application/pdf',${file.byteLength},4,'processed');
      INSERT INTO document_chunks (document_id, seq, text) VALUES (1,0,'text'), (2,0,'text');`);
    for (const id of [1, 2]) t.sqlite.prepare("INSERT INTO document_file_chunks VALUES (?,0,?)").run(id, file);
    const call = (path: string, init: RequestInit = {}, auth = token(good())) =>
      internalRoutes(new Request(`https://x${path}`, { ...init, headers: { Authorization: `Bearer ${auth}`, ...(init.headers ?? {}) } }),
        t.env, new URL(`https://x${path}`), json, verify);
    return { ...t, call };
  }

  it("rejects unauthenticated internal requests and anything not signed for this repository", async () => {
    const { call, r2 } = withDoc();
    expect((await call("/api/archive/internal/original/1", {}, "not-a-token")).status).toBe(401);
    expect((await call("/api/archive/internal/original/1", {}, token({ ...good(), repository: "x/y" }))).status).toBe(401);
    expect(r2.gets + r2.puts).toBe(0);
  });

  it("uploads with a verified checksum, deduplicates identical files, and serves the R2 copy after release", async () => {
    const { call, r2, sqlite, env } = withDoc();
    // This route checks wall-clock time, unlike the fixed-time guard unit tests.
    sqlite.prepare("UPDATE r2_state SET verified_at=? WHERE id=1").run(new Date().toISOString());
    const put = (id: number, body: Uint8Array, digest = sha) => call(`/api/archive/internal/original/${id}`, {
      method: "PUT", body, headers: { "X-Content-SHA256": digest, "Content-Length": String(body.byteLength) },
    });
    expect((await put(1, file, "0".repeat(64))).status).toBe(502); // R2 rejects a wrong checksum
    expect(sqlite.prepare("SELECT stored_bytes FROM r2_state").get()).toEqual({ stored_bytes: 0 });
    expect((await put(1, file)).status).toBe(201);
    expect((await put(1, file)).status).toBe(200); // retry is idempotent: no second object
    expect(r2.objects.size).toBe(1);
    // Verification reads the R2 object itself, even though D1 still holds a copy.
    expect((await call("/api/archive/internal/original/1")).headers.get("X-Reinman-Source")).toBe("d1");
    const gets = r2.gets;
    const back = await call("/api/archive/internal/original/1?from=archive");
    expect(back.headers.get("X-Reinman-Source")).toBe("r2");
    expect(r2.gets).toBe(gets + 1);
    expect(createHash("sha256").update(new Uint8Array(await back.arrayBuffer())).digest("hex")).toBe(sha);
    // A damaged R2 object is detected by the read-back even while the D1 copy is intact.
    const stored = r2.objects.get(objectKey(sha))!;
    r2.objects.set(objectKey(sha), { ...stored, bytes: new TextEncoder().encode("damaged") });
    const bad = await call("/api/archive/internal/original/1?from=archive");
    expect(createHash("sha256").update(new Uint8Array(await bad.arrayBuffer())).digest("hex")).not.toBe(sha);
    r2.objects.set(objectKey(sha), stored);
    expect((await call("/api/archive/internal/verified/1", { method: "POST", body: JSON.stringify({ sha256: sha }) })).status).toBe(200);
    // An identical file shares the verified object: no Class A, no extra storage.
    const putsBefore = r2.puts;
    expect((await put(2, file)).status).toBe(201);
    expect(r2.puts).toBe(putsBefore);
    expect(sqlite.prepare("SELECT object_key FROM archive_objects WHERE document_id=2").get()).toEqual({ object_key: objectKey(sha) });
    // Release only verified copies; document 2 is not verified yet and keeps its D1 chunks.
    const rel = await adminRoutes(new Request("https://x/api/infra/archive/release", { method: "POST" }), env,
      new URL("https://x/api/infra/archive/release"), json, false);
    expect(await rel.json()).toMatchObject({ released: 1 });
    expect(sqlite.prepare("SELECT document_id FROM document_file_chunks").all()).toEqual([{ document_id: 2 }]);
    const fromR2 = await readOriginal(env, 1);
    expect(fromR2.source).toBe("r2");
    // The download route serves the archived original through the guard.
    const res = await worker.fetch(new Request("https://x/api/documents/1/file?download"),
      { ...env, AUTH_DISABLED: "true" } as unknown as Parameters<typeof worker.fetch>[1]);
    expect(new Uint8Array(await res.arrayBuffer())).toEqual(file);
    // Paused guard: the original is unavailable but nothing is lost, and the reason is explicit.
    sqlite.prepare("UPDATE r2_state SET paused=1, pause_reason='test'").run();
    const paused = await worker.fetch(new Request("https://x/api/documents/1/file?download"),
      { ...env, AUTH_DISABLED: "true" } as unknown as Parameters<typeof worker.fetch>[1]);
    expect(paused.status).toBe(503);
    expect(await paused.text()).toContain("extracted text is still available");
    const view = await worker.fetch(new Request("https://x/api/documents/1/file"),
      { ...env, AUTH_DISABLED: "true" } as unknown as Parameters<typeof worker.fetch>[1]);
    expect(await view.text()).toBe("text");
  });

  it("refuses an upload the guard does not allow, without touching R2", async () => {
    const { call, r2, sqlite } = withDoc();
    sqlite.prepare("UPDATE infra_limits SET value=10 WHERE key='r2_storage_bytes'").run();
    const res = await call("/api/archive/internal/original/1", {
      method: "PUT", body: file, headers: { "X-Content-SHA256": sha, "Content-Length": String(file.byteLength) },
    });
    expect(res.status).toBe(503);
    expect(r2.puts).toBe(0);
    expect(sqlite.prepare("SELECT COUNT(*) AS n FROM document_file_chunks WHERE document_id=1").get()).toEqual({ n: 1 });
  });

  it("keeps infrastructure controls read-only without a private sign-in", async () => {
    const { env } = withDoc();
    const res = await worker.fetch(new Request("https://x/api/infra/r2/resume", { method: "POST", headers: { "Content-Type": "application/json" } }),
      { ...env, AUTH_DISABLED: "true" } as unknown as Parameters<typeof worker.fetch>[1]);
    expect(res.status).toBe(403);
    const anon = await worker.fetch(new Request("https://x/api/infra/status"), { ...env, AUTH_DISABLED: "false" } as unknown as Parameters<typeof worker.fetch>[1]);
    expect(anon.status).toBe(401);
  });

  it("pauses imports without discarding anything already stored", async () => {
    const { env, sqlite } = withDoc();
    sqlite.prepare("UPDATE infra_limits SET value=1 WHERE key='imports_paused'").run();
    const res = await worker.fetch(new Request("https://x/api/documents", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ filename: "n.txt", text: "x" }),
    }), { ...env, AUTH_DISABLED: "true" } as unknown as Parameters<typeof worker.fetch>[1]);
    expect(res.status).toBe(503);
    expect(await res.text()).toContain("Nothing was saved");
    expect(sqlite.prepare("SELECT COUNT(*) AS n FROM documents").get()).toEqual({ n: 2 });
  });
});

describe("stalled uploads", () => {
  const env = (sqlite: ReturnType<typeof migratedSqlite>) =>
    ({ DB: d1(sqlite), AUTH_DISABLED: "true" }) as unknown as Parameters<typeof worker.fetch>[1];
  async function fingerprint(bytes: Uint8Array) {
    const digest = await crypto.subtle.digest("SHA-256", bytes);
    return JSON.stringify([Array.from(new Uint8Array(digest)), null, null]);
  }
  const upload = (e: Parameters<typeof worker.fetch>[1], bytes: Uint8Array) => worker.fetch(new Request("https://x/api/documents", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ filename: "fair-grounds_race-1_PP.pdf", mime: "application/pdf", text: "Race 1 text", original: Buffer.from(bytes).toString("base64") }),
  }), e);

  it("lets a re-upload of the same file finish a stalled attempt under the same id", async () => {
    const sqlite = migratedSqlite();
    const file = new TextEncoder().encode("%PDF-1.7 full program");
    sqlite.exec(`INSERT INTO documents (id, uploaded_at, filename, size_bytes, chars, status)
      VALUES (234, '2026-11-28T02:02:18.603Z', 'fair-grounds_race-1_PP.pdf', ${file.byteLength}, 11, 'uploading');
      INSERT INTO document_chunks VALUES (234, 0, 'Race 1 text');`);
    sqlite.prepare("INSERT INTO document_upload_fingerprints VALUES (?, 234)").run(await fingerprint(file));
    const res = await upload(env(sqlite), file);
    expect(res.status).toBe(201);
    expect(await res.json()).toMatchObject({ ok: true, id: 234 });
    expect(sqlite.prepare("SELECT status FROM documents WHERE id=234").get()).toEqual({ status: "pending" });
    expect(sqlite.prepare("SELECT COUNT(*) AS n FROM document_chunks WHERE document_id=234").get()).toEqual({ n: 1 });
    expect(new Uint8Array(sqlite.prepare("SELECT bytes FROM document_file_chunks WHERE document_id=234").get()!.bytes as Uint8Array)).toEqual(file);
    expect(sqlite.prepare("SELECT COUNT(*) AS n FROM documents").get()).toEqual({ n: 1 });
    // A second upload of the now-complete file is a plain duplicate.
    expect(await (await upload(env(sqlite), file)).json()).toMatchObject({ duplicate: true, id: 234 });
  });

  it("does not take over an upload that may still be in progress", async () => {
    const sqlite = migratedSqlite();
    const file = new TextEncoder().encode("%PDF-1.7 in flight");
    sqlite.exec(`INSERT INTO documents (id, filename, chars, status) VALUES (9, 'x.pdf', 1, 'uploading')`); // uploaded now
    sqlite.prepare("INSERT INTO document_upload_fingerprints VALUES (?, 9)").run(await fingerprint(file));
    expect((await upload(env(sqlite), file)).status).toBe(409);
    expect(sqlite.prepare("SELECT status FROM documents WHERE id=9").get()).toEqual({ status: "uploading" });
  });
});
