/* CL-931: a file taken out of an unsent chat message is deleted on the server, in memory (the server is a fake `fetch`). */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { useChat } from "./queries";

afterEach(() => vi.unstubAllGlobals());

const ID = "at_0CS8V5F5GE6X";
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const refuse = (status: number, code: string, detail: unknown = null) => () => Promise.resolve(json(status, { error: { code, message: "no", detail } }));
const FOREIGN = refuse(400, "attachment_foreign");
const KEY_LIKE = refuse(400, "validation_error", { reason: "key_like" });
const GATED = refuse(409, "dispatch_gated");
const settle = () => act(async () => { for (let i = 0; i < 20; i++) await Promise.resolve(); await new Promise((done) => setTimeout(done)); });

/** A chat with one file going up; `arrive` ends the upload, `answers` what each send gets (a send without one waits for ever). */
function chat(...answers: (() => Promise<Response>)[]) {
  const deleted: string[] = [];
  let arrive: (answer: Response) => void = () => {};
  vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
    if (init?.method === "DELETE") { deleted.push(url); return Promise.resolve(new Response(null, { status: 204 })); }
    if (url.endsWith("/api/attachments")) return new Promise<Response>((done) => { arrive = done; });
    return (init?.method === "POST" && answers.shift()?.()) || new Promise(() => {});
  }));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  const { result } = renderHook(() => useChat("lead", "ada"), { wrapper });
  act(() => result.current.attach([new File(["x"], "wrong.txt", { type: "text/plain" })]));
  const uploaded = async () => { arrive(json(201, { attachment: { id: ID, filename: "wrong.txt", mime: "text/plain", size: 1 } })); await settle(); };
  const remove = async () => { act(() => result.current.removeFile(result.current.draft.files[0].id)); await settle(); };
  return { result, deleted, uploaded, remove };
}

it("deletes the file when its chip is removed, also when it was still going up", async () => {
  const ready = chat();
  await ready.uploaded();
  await ready.remove();
  expect(ready.deleted).toEqual([`/api/attachments/${ID}`]);
  expect(ready.result.current.draft.files).toEqual([]);

  const early = chat();
  await settle();
  await early.remove();
  expect(early.deleted).toEqual([]);
  await early.uploaded();
  expect(early.deleted).toEqual([`/api/attachments/${ID}`]);
  expect(early.result.current.draft.files).toEqual([]);
});

it("keeps a file that is in the message being sent, or in one whose answer was lost, whatever a later try gets", async () => {
  const waiting = chat();
  await waiting.uploaded();
  act(() => waiting.result.current.submit());
  await settle();
  await waiting.remove();
  expect(waiting.deleted).toEqual([]);

  // The first message arrived but its answer was lost; the changed text is a new message, and that one is refused.
  const broken = () => Promise.reject(new TypeError("connection lost"));
  const proxy = () => Promise.resolve(new Response("<html>Request timeout</html>", { status: 408 }));
  for (const [lost, refusal] of [[broken, null], [broken, FOREIGN], [proxy, FOREIGN], [refuse(503, "busy"), FOREIGN], [broken, KEY_LIKE], [broken, GATED]] as const) {
    const again = chat(lost, ...(refusal ? [refusal] : []));
    await again.uploaded();
    act(() => again.result.current.submit());
    await settle();
    expect(again.result.current.draft.error).toBe(true);
    if (refusal) {
      act(() => { again.result.current.updateDraft({ text: "changed" }); });
      act(() => again.result.current.submit());
      await settle();
      expect(again.result.current.draft.reason ?? again.result.current.draft.gated).toBeTruthy(); // the second try was refused
    }
    await again.remove();
    expect(again.deleted).toEqual([]);
    expect(again.result.current.draft.files).toEqual([]);
  }
});

it("deletes the file after a clear refusal: that message was not stored", async () => {
  for (const refusal of [KEY_LIKE, refuse(403, "forbidden")]) {
    const refused = chat(refusal);
    await refused.uploaded();
    act(() => refused.result.current.submit());
    await settle();
    expect(refused.result.current.draft.error).toBe(true);
    await refused.remove();
    expect(refused.deleted).toEqual([`/api/attachments/${ID}`]);
  }
});
