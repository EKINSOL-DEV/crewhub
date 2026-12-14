/* CL-532 slice F, the browser contract of the terminal view (the outside review's short read on #1066): a clock of its own that keeps running while the tab is hidden, EVERY request carrying the view's signal, the typed line cleared ON SUBMIT, and
   `pagehide` ending the view in any state. Fake timers, a fake fetch that can stall, no network. */
import { act, cleanup, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

vi.mock("../../i18n", async () => {
  const dict = (await import("../../i18n/en/terminal")).default as Record<string, string>;
  return { useT: () => ({ t: (k: string, v?: Record<string, string | number>) => (dict[k] ?? k).replace(/\{(\w+)\}/g, (_, n: string) => String(v?.[n] ?? "")) }) };
});

import { TerminalView } from "./TerminalView";
import { useTerminalView } from "./useTerminalView";

const LEASE = { lease: "pl_test", agent: "press-lead", expiresInS: 20, idleCloseS: 600, refreshS: 2 };
const SCREEN = { state: "open", input: true, snapshot: { lines: ["secret screen text"], hint: "none", at: "2026-10-26T10:00:00Z", seq: 1 } };
const json = (body: unknown, status = 200) => new Response(status === 204 ? null : JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

interface Call { url: string; init: RequestInit }
let calls: Call[] = [];
let hold: Record<string, (() => Response) | "stall"> = {};
let hidden = false;

/* A fetch that answers by path, can STALL (it settles only when its signal aborts: then it rejects like the real one) and records every call. */
function fakeFetch(url: string, init: RequestInit = {}): Promise<Response> {
  calls.push({ url, init });
  const tail = url.replace(/^.*\/terminal/, "") || "/open";
  const route = Object.entries(hold).find(([k]) => tail.endsWith(k))?.[1];
  if (route === "stall")
    return new Promise<Response>((_, reject) => init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))));
  if (route) return Promise.resolve(route());
  if (tail === "/open") return Promise.resolve(json(LEASE, 201));
  if (tail.endsWith("/read")) return Promise.resolve(json(SCREEN));
  return Promise.resolve(json(null, 204));
}
const setHidden = (on: boolean) => { hidden = on; act(() => { document.dispatchEvent(new Event("visibilitychange")); }); };
const flush = (ms = 0) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

beforeEach(() => {
  vi.useFakeTimers();
  calls = [];
  hold = {};
  hidden = false;
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  vi.stubGlobal("fetch", vi.fn(fakeFetch));
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); });

const closes = () => calls.filter((c) => c.url.endsWith("/close"));

it("a hidden tab still ends the view at the idle limit and clears the screen without waiting for the server", async () => {
  const { result } = renderHook(() => useTerminalView("press-lead", true));
  await flush();
  expect(result.current.state.phase).toBe("open");
  await flush(100);
  expect(result.current.state.lines).toEqual(["secret screen text"]);
  setHidden(true);
  await flush(9 * 60_000);
  expect(result.current.state.phase).toBe("open"); // not yet: 9 minutes without owner activity
  await flush(61_000);
  expect(result.current.state).toMatchObject({ phase: "closed", reason: "idle", lines: [] });
  expect(closes()).toHaveLength(1); // the server is told
  // coming back after a hide longer than the lease ends it at once too (a fresh view)
  cleanup();
  const again = renderHook(() => useTerminalView("press-lead", true));
  await flush(100);
  setHidden(true);
  await flush(25_000);
  setHidden(false);
  expect(again.result.current.state).toMatchObject({ phase: "closed", reason: "expired", lines: [] });
});

it("every request carries the view's signal, and closing aborts a send that is still stalled", async () => {
  const { result } = renderHook(() => useTerminalView("press-lead", true));
  await flush(100);
  await act(async () => { await result.current.enableInput(); });
  hold["/text"] = "stall";
  let sent: Promise<boolean> | undefined;
  act(() => { sent = result.current.text("a line that must not stay in flight"); });
  await flush(9000); // a heartbeat goes out meanwhile
  const stalled = calls.find((c) => c.url.endsWith("/text"))!;
  expect(stalled.init.signal?.aborted).toBe(false);
  const viewSignals = calls.filter((c) => !c.url.endsWith("/close")).map((c) => c.init.signal);
  expect(viewSignals.length).toBeGreaterThan(4); // open, read(s), input, text, heartbeat
  expect(viewSignals.every((s) => s instanceof AbortSignal)).toBe(true); // none without the view's signal
  expect(new Set(viewSignals).size).toBe(1); // the SAME one
  act(() => result.current.close());
  expect(stalled.init.signal?.aborted).toBe(true); // nothing pending keeps the line
  await act(async () => { expect(await sent).toBe(false); });
  expect(result.current.state).toMatchObject({ phase: "closed", reason: "closed", lines: [] });
  expect(closes()[0].init.keepalive).toBe(true);
});

it("pagehide ends the view in ANY state, opening included, and the view stays closed", async () => {
  hold["/open"] = "stall"; // the open request has not answered yet
  const { result } = renderHook(() => useTerminalView("press-lead", true));
  await flush(10);
  expect(result.current.state.phase).toBe("opening");
  const opening = calls[0];
  act(() => { window.dispatchEvent(new Event("pagehide")); });
  expect(result.current.state).toMatchObject({ phase: "closed", reason: "left", lines: [] });
  expect(opening.init.signal?.aborted).toBe(true);
  await flush(5000);
  expect(result.current.state.phase).toBe("closed"); // a late answer never reopens it
  // and an open view leaves the same way
  hold = {};
  cleanup();
  const open = renderHook(() => useTerminalView("press-lead", true));
  await flush(100);
  expect(open.result.current.state.phase).toBe("open");
  act(() => { window.dispatchEvent(new Event("pagehide")); });
  expect(open.result.current.state).toMatchObject({ phase: "closed", reason: "left", lines: [] });
  expect(closes().length).toBe(1);
});

it("the typed line is cleared ON SUBMIT, before the answer, and a refused send never puts it back", async () => {
  render(<TerminalView agentId="press-lead" name="press-lead" onBack={() => undefined} />);
  await flush(100);
  const box = screen.getByLabelText("One line of text");
  fireEvent.change(box, { target: { value: "my private line" } });
  expect(box).toHaveValue("my private line");
  let answer: (r: Response) => void = () => undefined;
  vi.stubGlobal("fetch", vi.fn((url: string, init: RequestInit = {}) => (url.endsWith("/text") ? (calls.push({ url, init }), new Promise<Response>((res) => { answer = res; })) : fakeFetch(url, init))));
  fireEvent.keyDown(box, { key: "Enter" });
  expect(box).toHaveValue(""); // gone while the request is still running
  await act(async () => { answer(json({ error: { code: "validation_error", message: "not an acceptable text line" } }, 422)); });
  await flush(10);
  expect(screen.getByTestId("terminal-refusal")).toHaveTextContent("not an acceptable text line"); // the server's own sentence
  expect(box).toHaveValue(""); // never put back
});
