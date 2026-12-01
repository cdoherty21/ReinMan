/// <reference types="node" />
// Test helpers: a D1Database over node:sqlite (batches are transactions, like D1) and an
// in-memory R2 bucket that, like R2, rejects a put whose sha256 does not match.
import { createHash } from "node:crypto";
import { readdirSync, readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";

const bindable = (v: unknown) => (v instanceof ArrayBuffer ? new Uint8Array(v) : v === undefined ? null : v);

export function migratedSqlite(): DatabaseSync {
  const sqlite = new DatabaseSync(":memory:");
  for (const f of readdirSync("worker/migrations").filter((n) => n.endsWith(".sql")).sort())
    sqlite.exec(readFileSync(`worker/migrations/${f}`, "utf8"));
  return sqlite;
}

export function d1(sqlite: DatabaseSync): D1Database {
  const size = () => {
    const r = sqlite.prepare("SELECT page_count * page_size AS s FROM pragma_page_count(), pragma_page_size()").get() as { s: number };
    return r.s;
  };
  const stmt = (sql: string, params: unknown[] = []) => {
    const exec = () => {
      const s = sqlite.prepare(sql);
      const p = params.map(bindable) as never[];
      const returns = /^\s*(SELECT|WITH|PRAGMA)/i.test(sql) || /\bRETURNING\b/i.test(sql);
      if (returns) {
        const results = s.all(...p);
        return { results, meta: { changes: /^\s*SELECT/i.test(sql) ? 0 : results.length, size_after: size() } };
      }
      const r = s.run(...p);
      return { results: [], meta: { changes: Number(r.changes), last_row_id: Number(r.lastInsertRowid), size_after: size() } };
    };
    return {
      bind: (...p: unknown[]) => stmt(sql, p),
      first: async (col?: string) => {
        const row = (exec().results[0] as Record<string, unknown> | undefined) ?? null;
        return col && row ? row[col] : row;
      },
      all: async () => ({ success: true, ...exec() }),
      run: async () => ({ success: true, ...exec() }),
      raw: async () => exec().results.map((r) => Object.values(r as object)),
      _exec: exec,
    };
  };
  return {
    prepare: (sql: string) => stmt(sql),
    batch: async (list: ReturnType<typeof stmt>[]) => {
      sqlite.exec("BEGIN");
      try {
        const out = list.map((s) => ({ success: true, ...s._exec() }));
        sqlite.exec("COMMIT");
        return out;
      } catch (e) {
        sqlite.exec("ROLLBACK");
        throw e;
      }
    },
    exec: async (sql: string) => { sqlite.exec(sql); return { count: 1, duration: 0 }; },
  } as unknown as D1Database;
}

export class FakeR2 {
  objects = new Map<string, { bytes: Uint8Array; sha256: string; meta: Record<string, string> }>();
  puts = 0; gets = 0; heads = 0;
  async put(key: string, body: ReadableStream | ArrayBuffer | Uint8Array | null, opts: { sha256?: string; customMetadata?: Record<string, string> } = {}) {
    this.puts++;
    const bytes = body instanceof ReadableStream ? new Uint8Array(await new Response(body).arrayBuffer())
      : body instanceof ArrayBuffer ? new Uint8Array(body) : (body ?? new Uint8Array());
    const sha = createHash("sha256").update(bytes).digest("hex");
    if (opts.sha256 && opts.sha256 !== sha) throw new Error("BadDigest: sha256 mismatch");
    this.objects.set(key, { bytes, sha256: sha, meta: opts.customMetadata ?? {} });
    return { key, size: bytes.byteLength };
  }
  async get(key: string) {
    this.gets++;
    const o = this.objects.get(key);
    return o ? { body: new Response(o.bytes).body!, size: o.bytes.byteLength } : null;
  }
  async head(key: string) {
    this.heads++;
    const o = this.objects.get(key);
    return o ? { size: o.bytes.byteLength, checksums: { sha256: Uint8Array.from(Buffer.from(o.sha256, "hex")).buffer } } : null;
  }
}
