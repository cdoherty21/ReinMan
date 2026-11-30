/// <reference types="node" />
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { expect, it } from "vitest";
import worker from "./index";

it("requeues a failed document once and keeps the original chunks", async () => {
  const sqlite = new DatabaseSync(":memory:");
  sqlite.exec(readFileSync("worker/migrations/0002_documents.sql", "utf8"));
  sqlite.exec(`
    INSERT INTO documents(id,filename,chars,status,error) VALUES
      (1,'one.pdf',4,'error','failed'), (2,'two.pdf',4,'processed',NULL);
    INSERT INTO document_chunks(document_id,seq,text) VALUES (1,0,'text');
  `);
  const db = {
    prepare(sql: string) {
      return { bind: (...params: number[]) => ({ first: async () => sqlite.prepare(sql).get(...params) }) };
    },
  };
  const retry = (id: number, authenticated: boolean) => worker.fetch(
    new Request(`https://test.invalid/api/documents/${id}/retry`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
    }),
    { AUTH_DISABLED: authenticated ? "true" : "false", DB: db } as unknown as Parameters<typeof worker.fetch>[1],
  );

  expect((await retry(1, false)).status).toBe(401);
  expect((await retry(1, true)).status).toBe(200);
  const { writes } = sqlite.prepare("SELECT total_changes() AS writes").get()!;
  expect((await retry(1, true)).status).toBe(409);
  expect((await retry(2, true)).status).toBe(409);
  expect(sqlite.prepare("SELECT total_changes() AS writes").get()?.writes).toBe(writes);
  expect(sqlite.prepare("SELECT status,error FROM documents WHERE id=1").get()).toMatchObject({ status: "pending", error: null });
  expect(sqlite.prepare("SELECT text FROM document_chunks WHERE document_id=1").get()?.text).toBe("text");
});
