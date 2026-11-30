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
