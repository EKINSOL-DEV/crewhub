/* CL-931: a file taken out of an unsent chat message is deleted on the server, in memory (the server is a fake `fetch`). */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { useChat } from "./queries";

afterEach(() => vi.unstubAllGlobals());

const ID = "at_0CS8V5F5GE6X";
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const settle = () => act(async () => { for (let i = 0; i < 20; i++) await Promise.resolve(); await new Promise((done) => setTimeout(done)); });

/** A chat with one file going up; `arrive` ends the upload, `answer` what a send gets (never, when it is not given). */
function chat(answer?: Response) {
  const deleted: string[] = [];
  let arrive: (answer: Response) => void = () => {};
  vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
    if (init?.method === "DELETE") { deleted.push(url); return Promise.resolve(new Response(null, { status: 204 })); }
    if (url.endsWith("/api/attachments")) return new Promise<Response>((done) => { arrive = done; });
    if (init?.method === "POST" && answer) return Promise.resolve(answer);
    return new Promise(() => {});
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

it("keeps a file that a sent message may already hold, and deletes it once the server refused that message", async () => {
  const waiting = chat();
  await waiting.uploaded();
  act(() => waiting.result.current.submit());
  await settle();
  await waiting.remove();
  expect(waiting.deleted).toEqual([]);

  const refused = chat(json(400, { error: { code: "attachment_foreign", message: "Unknown attachment" } }));
  await refused.uploaded();
  act(() => refused.result.current.submit());
  await settle();
  expect(refused.result.current.draft.reason).toBe("attachment_foreign");
  await refused.remove();
  expect(refused.deleted).toEqual([`/api/attachments/${ID}`]);
});
