// Verifies GitHub Actions OIDC identity tokens, so the engine (running in this repository's
// workflows on main) can reach the private archive without a stored shared secret.

export const OIDC_AUDIENCE = "rein-man-archive";
const ISSUER = "https://token.actions.githubusercontent.com";
const JWKS_URL = `${ISSUER}/.well-known/jwks`;

type Jwk = JsonWebKey & { kid?: string };
let cachedKeys: { at: number; keys: Jwk[] } | null = null;

function b64urlBytes(s: string): Uint8Array<ArrayBuffer> {
  const pad = s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4);
  return Uint8Array.from(atob(pad), (c) => c.charCodeAt(0));
}

async function keys(fetcher: typeof fetch, refresh = false): Promise<Jwk[]> {
  if (!refresh && cachedKeys && Date.now() - cachedKeys.at < 3_600_000) return cachedKeys.keys;
  const r = await fetcher(JWKS_URL);
  if (!r.ok) throw new Error(`JWKS ${r.status}`);
  cachedKeys = { at: Date.now(), keys: ((await r.json()) as { keys: Jwk[] }).keys };
  return cachedKeys.keys;
}

export interface OidcOptions {
  repo: string;
  now?: number;
  fetcher?: typeof fetch;
  /** Test hook: supply keys instead of fetching GitHub's. */
  jwks?: Jwk[];
}

/** Returns the claims when the token is a valid GitHub Actions token for ``repo`` on main. */
export async function verifyGithubOidc(token: string, opts: OidcOptions): Promise<Record<string, unknown> | null> {
  const parts = token.split(".");
  if (parts.length !== 3) return null;
  let header: { alg?: string; kid?: string };
  let claims: Record<string, unknown>;
  try {
    header = JSON.parse(new TextDecoder().decode(b64urlBytes(parts[0])));
    claims = JSON.parse(new TextDecoder().decode(b64urlBytes(parts[1])));
  } catch {
    return null;
  }
  if (header.alg !== "RS256" || !header.kid) return null;
  const fetcher = opts.fetcher ?? fetch;
  let key = (opts.jwks ?? (await keys(fetcher))).find((k) => k.kid === header.kid);
  if (!key && !opts.jwks) key = (await keys(fetcher, true)).find((k) => k.kid === header.kid);
  if (!key) return null;
  const crypto_key = await crypto.subtle.importKey(
    "jwk", { kty: key.kty, n: key.n, e: key.e, alg: "RS256", ext: true },
    { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["verify"],
  );
  const ok = await crypto.subtle.verify(
    "RSASSA-PKCS1-v1_5", crypto_key, b64urlBytes(parts[2]), new TextEncoder().encode(`${parts[0]}.${parts[1]}`),
  );
  if (!ok) return null;
  const now = Math.floor((opts.now ?? Date.now()) / 1000);
  const aud = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
  if (claims.iss !== ISSUER || !aud.includes(OIDC_AUDIENCE)) return null;
  if (typeof claims.exp !== "number" || claims.exp < now - 30) return null;
  if (typeof claims.nbf === "number" && claims.nbf > now + 30) return null;
  if (String(claims.repository ?? "").toLowerCase() !== opts.repo.toLowerCase()) return null;
  if (claims.ref !== "refs/heads/main") return null;
  return claims;
}
