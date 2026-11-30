export const providers = {
  formfav: "FORMFAV_API_KEY",
  horseracingapi: "HORSERACINGAPI_KEY",
  apihorseracing: "APIHORSERACING_KEY",
  sportstatsapi: "SPORTSTATS_API_KEY",
  puntersedge: "PUNTERSEDGE_API_KEY",
  firecrawl: "FIRECRAWL_API_KEY",
} as const;

type Provider = keyof typeof providers;

const REPOSITORY = "cdoherty21/ReinMan";
const SECRETS_URL = `https://api.github.com/repos/${REPOSITORY}/actions/secrets`;
const STATUS_VALUES = new Set(["connected", "missing", "unchecked", "rejected", "restricted", "limited", "unavailable"]);

type Json = (body: unknown, status?: number) => Response;

export async function integrations(req: Request, url: URL, db: D1Database, token: string | undefined, json: Json) {
  if (req.method === "GET" && url.pathname === "/api/integrations") {
    const run = await db.prepare(
      "SELECT finished_at, details FROM job_runs WHERE job='integrations' AND status='ok' ORDER BY id DESC LIMIT 1",
    ).first<{ finished_at: string; details: string }>();
    const connections = run ? JSON.parse(run.details).connections : null;
    const statuses = Object.fromEntries(Object.keys(providers).map((id) => [
      id, STATUS_VALUES.has(connections?.[id]) ? connections[id] : "unchecked",
    ]));
    return json({ statuses, checkedAt: run?.finished_at ?? null, rotationEnabled: Boolean(token) });
  }

  if (!token) return json({ error: "Manage this key in GitHub Actions Secrets." }, 503);
  const headers = {
    Authorization: `Bearer ${token}`,
    Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "ReinMan",
  };
  try {
    if (req.method === "GET" && url.pathname === "/api/integrations/public-key") {
      const response = await fetch(`${SECRETS_URL}/public-key`, { headers, redirect: "error" });
      if (!response.ok) return json({ error: "GitHub's encryption key is unavailable." }, 502);
      const { key, key_id } = await response.json<{ key?: string; key_id?: string }>();
      return key && key_id ? json({ key, key_id }) : json({ error: "Invalid GitHub public key." }, 502);
    }
    const id = url.pathname.slice("/api/integrations/".length);
    if (req.method !== "POST" || !Object.hasOwn(providers, id))
      return json({ error: "Integration not found." }, 404);
    if (req.headers.get("Origin") !== url.origin)
      return json({ error: "Origin rejected." }, 403);
    const body = await req.json<{ encrypted_value?: string; key_id?: string }>().catch(() => null);
    const encrypted = body?.encrypted_value;
    const keyId = body?.key_id;
    if (typeof encrypted !== "string" || encrypted.length < 68 || encrypted.length > 6000 ||
        !/^[A-Za-z0-9+/]+={0,2}$/.test(encrypted) || encrypted.length % 4 ||
        typeof keyId !== "string" || !/^[A-Za-z0-9_-]{1,128}$/.test(keyId))
      return json({ error: "Invalid encrypted credential." }, 400);
    const response = await fetch(`${SECRETS_URL}/${providers[id as Provider]}`, {
      method: "PUT", headers: { ...headers, "Content-Type": "application/json" },
      body: JSON.stringify({ encrypted_value: encrypted, key_id: keyId }),
      redirect: "error",
    });
    return response.status === 201 || response.status === 204
      ? json({ saved: true })
      : json({ error: "GitHub did not save the credential." }, 502);
  } catch {
    return json({ error: "GitHub is temporarily unavailable." }, 502);
  }
}
