import { useRef, useState } from "react";
import type { FormEvent } from "react";
import { api, fmtDate, useApi } from "../lib";
import Infrastructure from "./Infrastructure";

const providers = [
  ["formfav", "FormFav"],
  ["horseracingapi", "HorseRacingAPI.org"],
  ["apihorseracing", "APIHorseRacing.com"],
  ["sportstatsapi", "SportStatsAPI"],
  ["puntersedge", "PuntersEdge"],
  ["firecrawl", "Firecrawl"],
] as const;

type Provider = typeof providers[number][0];
const labels = {
  connected: "Connected",
  missing: "Key missing",
  unchecked: "Awaiting check",
  rejected: "Key rejected",
  restricted: "Plan or access restricted",
  limited: "Provider limit reached",
  unavailable: "Provider unavailable",
};

interface Report {
  statuses: Record<Provider, keyof typeof labels>;
  collections?: Partial<Record<Provider, {
    date: string | null; requests: number | null; matched: number; unmatched: number; conflicts: number;
  }[]>>;
  checkedAt: string | null;
  rotationEnabled: boolean;
}

export default function Settings() {
  const { data, error, reload } = useApi<Report>("/api/integrations");
  const secret = useRef<HTMLInputElement>(null);
  const [editing, setEditing] = useState<Provider | null>(null);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState("");
  const [pending, setPending] = useState<Partial<Record<Provider, number>>>({});

  async function rotate(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!editing || !secret.current || saving) return;
    const value = secret.current.value.trim();
    if (!value) return;
    secret.current.value = "";
    setSaving(true);
    setMessage("");
    try {
      const [{ default: sodium }, { key, key_id }] = await Promise.all([
        import("libsodium-wrappers"),
        api<{ key: string; key_id: string }>("/api/integrations/public-key"),
      ]);
      await sodium.ready;
      const variant = sodium.base64_variants.ORIGINAL;
      const sealed = sodium.crypto_box_seal(value, sodium.from_base64(key, variant));
      await api(`/api/integrations/${editing}`, {
        method: "POST",
        body: JSON.stringify({ key_id, encrypted_value: sodium.to_base64(sealed, variant) }),
      });
      setPending((previous) => ({ ...previous, [editing]: Date.now() }));
      setMessage("Key saved in GitHub. The next daily check will verify it.");
      setEditing(null);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Could not save the key.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section>
      <h1>Settings</h1>
      <h2>Integrations</h2>
      <p className="muted">Connection checks use the credentials from the daily data job.</p>
      {data?.checkedAt && <p>Last checked {new Date(data.checkedAt).toLocaleString()}</p>}
      <button type="button" onClick={reload}>Refresh statuses</button>
      {error && <p role="alert">{error}</p>}
      {message && <p role="status">{message}</p>}
      {providers.map(([id, name]) => {
        const awaiting = (pending[id] ?? 0) > (data?.checkedAt ? Date.parse(data.checkedAt) : 0);
        return (
          <article className="card" key={id}>
            <h3>{name}</h3>
            <p>{awaiting ? "Awaiting next check" : labels[data?.statuses[id] ?? "unchecked"]}</p>
            {data?.collections?.[id]?.map((report, i) => (
              <p className="small muted" key={report.date ?? i}>
                {report.date ? `${fmtDate(report.date)} · ` : ""}
                {report.requests !== null ? `${report.requests} API requests · ` : ""}
                {report.matched} matched · {report.unmatched} unmatched · {report.conflicts} conflicts
              </p>
            ))}
            {editing === id ? (
              <form onSubmit={rotate}>
                <label htmlFor="integration-key">New API key</label>{" "}
                <input ref={secret} id="integration-key" type="password" autoComplete="off"
                  spellCheck={false} maxLength={1024} required disabled={saving} />{" "}
                <button type="submit" disabled={saving}>{saving ? "Saving…" : "Save key"}</button>{" "}
                <button type="button" disabled={saving} onClick={() => setEditing(null)}>Cancel</button>
              </form>
            ) : data?.rotationEnabled && (
              <button type="button" disabled={saving} onClick={() => { setMessage(""); setEditing(id); }}>Rotate key</button>
            )}
            {" "}<a href="https://github.com/cdoherty21/ReinMan/settings/secrets/actions" target="_blank" rel="noopener noreferrer">
              Manage in GitHub ↗
            </a>
          </article>
        );
      })}
      <Infrastructure />
    </section>
  );
}
