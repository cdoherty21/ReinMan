import { afterEach, describe, expect, it, vi } from "vitest";
import worker, { type Env } from "./index";
import { integrations } from "./integrations";

const url = new URL("https://reinman.test/api/integrations/formfav");
const json = (value: unknown, status = 200) => Response.json(value, { status });
const db = {} as D1Database;

function replacement(origin: string) {
  return new Request(url, {
    method: "POST",
    headers: { Origin: origin, "Content-Type": "application/json" },
    body: JSON.stringify({ key_id: "test_key", encrypted_value: "A".repeat(68) }),
  });
}

afterEach(() => vi.unstubAllGlobals());

describe("integration credentials", () => {
  it("requires a private sign-in", async () => {
    const get = new Request("https://reinman.test/api/integrations");
    const env = { DB: db } as Env;
    expect((await worker.fetch(get, env)).status).toBe(401);
    expect((await worker.fetch(get, { ...env, AUTH_DISABLED: "true" })).status).toBe(403);
  });

  it("rejects cross-origin rotation and only writes the allowlisted GitHub secret", async () => {
    const request = vi.fn(async () => new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", request);
    const rejected = await integrations(replacement("https://other.test"), url, db, "token", json);
    expect(rejected.status).toBe(403);
    expect(request).not.toHaveBeenCalled();
    const saved = await integrations(replacement(url.origin), url, db, "token", json);
    expect(saved.status).toBe(200);
    expect(request).toHaveBeenCalledWith(
      "https://api.github.com/repos/cdoherty21/ReinMan/actions/secrets/FORMFAV_API_KEY",
      expect.objectContaining({ method: "PUT", body: JSON.stringify({
        encrypted_value: "A".repeat(68), key_id: "test_key",
      }) }),
    );
  });
});

it("returns collection counters without exposing arbitrary job details", async () => {
  const date = "2026-11-29";
  const run = { finished_at: date, details: JSON.stringify({
    connections: { sportstatsapi: "connected" },
    collections: { sportstatsapi: [
      { date, requests: 4, matched: 8, unmatched: 2, conflicts: 1, privateBody: "must stay private" },
      { date: "2026-11-30", matched: 2, unmatched: 0, conflicts: 0 },
    ] },
  }) };
  const database = { prepare: () => ({ first: async () => run }) } as unknown as D1Database;
  const endpoint = new URL("/api/integrations", url);
  const report = await integrations(new Request(endpoint), endpoint, database, undefined, json);
  expect(await report.json()).toMatchObject({ statuses: { sportstatsapi: "connected" }, collections: {
    sportstatsapi: [
      { date, requests: 4, matched: 8, unmatched: 2, conflicts: 1 },
      { date: "2026-11-30", requests: null, matched: 2, unmatched: 0, conflicts: 0 },
    ],
  } });
  const second = await integrations(new Request(endpoint), endpoint, database, undefined, json);
  expect(await second.text()).not.toContain("privateBody");
});
