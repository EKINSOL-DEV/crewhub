import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { EventsProvider, invalidationsFor, useLiveStatus, useRetryStream } from "./events";
import { createCoordinator } from "./notifier";
import { featureKeys, scheduledKeys, threadKeys, rolesSwitchKey, rolesReadyKey } from "../api/keys";
import type { Envelope } from "../api/types";

/* Tabs of one browser: what one posts, the others hear. */
function tabs() {
  const channels = new Set<EventTarget>();
  return () => {
    const channel = Object.assign(new EventTarget(), {
      postMessage(data: unknown) {
        for (const other of channels) if (other !== channel) other.dispatchEvent(new MessageEvent("message", { data }));
      },
      close() { channels.delete(channel); },
    });
    channels.add(channel);
    return channel;
  };
}
const beat = new TextEncoder().encode('{"v":1,"seq":1,"type":"heartbeat"}\n');

let restricted = false;
vi.mock("./session", () => ({ useSession: () => ({ status: "authed", principal: { id: "reader", restricted } }) }));

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it("refreshes slowly when limited, never at a try, retries on request and catches up once on live data", async () => {
  vi.stubGlobal("BroadcastChannel", undefined);
  vi.spyOn(document, "hasFocus").mockReturnValue(true);
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const client = new QueryClient();
  const invalidate = vi.spyOn(client, "invalidateQueries");
  const request = vi.fn(async () => new Response(null, { status: 429 }));
  vi.stubGlobal("fetch", request);
  // Each wait gets up to a quarter longer by chance. Here an eighth: 15 s is 16.875 s, then 30 s is 33.75 s.
  vi.spyOn(Math, "random").mockReturnValue(0.5);
  restricted = true;
  const view = renderHook(() => ({ live: useLiveStatus(), retry: useRetryStream() }), {
    wrapper: ({ children }) => <QueryClientProvider client={client}><EventsProvider>{children}</EventsProvider></QueryClientProvider>,
  });
  expect(request).not.toHaveBeenCalled();
  restricted = false;
  view.rerender();
  for (const [wait, calls] of [[16_874, 1], [1, 2], [33_749, 2], [1, 3], [4_375, 3]] as const) {
    await act(() => vi.advanceTimersByTimeAsync(wait));
    expect(request).toHaveBeenCalledTimes(calls);
  }
  expect(view.result.current.live).toBe("limited");
  expect(invalidate).not.toHaveBeenCalled();
  await act(() => vi.advanceTimersByTimeAsync(35_000));
  expect(invalidate.mock.calls.filter(([filter]) => filter?.queryKey?.[0] === "board")).toHaveLength(1);
  invalidate.mockClear();
  request.mockResolvedValueOnce(new Response(new ReadableStream({
    start(c) { c.enqueue(new TextEncoder().encode('{"v":1,"seq":1,"type":"heartbeat"}\n')); },
  })));
  view.result.current.retry();
  view.result.current.retry();
  await act(() => vi.advanceTimersByTimeAsync(1));
  expect(view.result.current.live).toBe("live");
  // Hide during the debounce. The pending catch-up should run once on return.
  hidden.mockReturnValue(true);
  document.dispatchEvent(new Event("visibilitychange"));
  await act(() => vi.advanceTimersByTimeAsync(500));
  expect(invalidate).not.toHaveBeenCalled();
  hidden.mockReturnValue(false);
  document.dispatchEvent(new Event("visibilitychange"));
  await act(() => vi.advanceTimersByTimeAsync(500));
  expect(request).toHaveBeenCalledTimes(4);
  expect(invalidate.mock.calls.filter(([filter]) => filter?.queryKey?.[0] === "board")).toHaveLength(1);
  view.unmount();
  client.clear();
});

it("hands hidden slots to visible tabs and keeps one notifier when all ten are hidden", () => {
  const channels = new Set<EventTarget>();
  const tabs = Array.from({ length: 10 }, (_, n) => {
    const channel = Object.assign(new EventTarget(), {
      postMessage(data: unknown) {
        for (const other of channels) if (other !== channel) other.dispatchEvent(new MessageEvent("message", { data }));
      },
      close() { channels.delete(channel); },
    });
    channels.add(channel);
    const state = { visible: n === 0, active: false };
    const control = createCoordinator({
      channel, id: String(n), visible: () => state.visible, focused: () => state.visible,
      onStream: (active) => { state.active = active; },
    });
    return { state, control };
  });
  const active = () => tabs.filter((tab) => tab.state.active);
  expect(active()).toEqual([tabs[0]]);
  tabs[0].control.setLive(true);
  tabs[1].state.visible = true;
  tabs[1].control.announceFocus();
  tabs[1].control.setLive(true);
  tabs[0].state.visible = false;
  tabs[0].control.announceFocus();
  tabs[0].control.setLive(false);
  expect(active()).toEqual([tabs[1]]);
  tabs[1].state.visible = false;
  tabs[1].control.announceFocus();
  expect(active()).toEqual([tabs[1]]);
  expect(tabs.filter((tab) => tab.control.shouldShow())).toEqual([tabs[1]]);
  tabs[1].control.close();
  expect(tabs.filter((tab) => tab.control.shouldShow())).toEqual([tabs[0]]);
  tabs.forEach((tab, i) => { if (i !== 1) tab.control.close(); });
  expect(channels.size).toBe(0);
});

/* Two windows side by side: the person works in the other one. */
it.each([["with a stream", true, 5], ["without one", false, 10]])("a window that is only in view, %s, reads slowly, hears events at once and refreshes on a click", async (_, served, rounds) => {
  const open = tabs();
  vi.stubGlobal("BroadcastChannel", function () { return open(); });
  const other = createCoordinator({ channel: open(), id: "0", visible: () => true, focused: () => true });
  other.setLive(true);
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const focus = vi.spyOn(document, "hasFocus").mockReturnValue(false);
  let server: ReadableStreamDefaultController | undefined;
  vi.stubGlobal("fetch", async () => served ? new Response(new ReadableStream({ start(c) { server = c; c.enqueue(beat); } })) : new Response(null, { status: 429 }));
  const alive = setInterval(() => server?.enqueue(beat), 15_000);
  const team = vi.fn(async () => 1), board = vi.fn(async () => 1);
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: 5_000 } } });
  const view = renderHook(() => {
    useQuery({ queryKey: ["team"], queryFn: team, refetchInterval: 15_000 });
    useQuery({ queryKey: ["board", "alpha"], queryFn: board });
  }, { wrapper: ({ children }) => <QueryClientProvider client={client}><EventsProvider>{children}</EventsProvider></QueryClientProvider> });
  await act(() => vi.advanceTimersByTimeAsync(1_000));
  team.mockClear();
  board.mockClear();
  await act(() => vi.advanceTimersByTimeAsync(600_000));
  expect(team).toHaveBeenCalledTimes(rounds);
  expect(board).toHaveBeenCalledTimes(served ? 0 : rounds); // with a stream an event says when
  if (served) {
    server?.enqueue(new TextEncoder().encode('{"v":1,"seq":2,"type":"ticket.updated","payload":{},"project":{"slug":"alpha"}}\n'));
    await act(() => vi.advanceTimersByTimeAsync(200));
    expect(board).toHaveBeenCalledTimes(1);
  }
  await act(() => vi.advanceTimersByTimeAsync(20_000));
  team.mockClear();
  focus.mockReturnValue(true);
  window.dispatchEvent(new Event("focus"));
  await act(() => vi.advanceTimersByTimeAsync(200));
  expect(team).toHaveBeenCalledTimes(1);
  clearInterval(alive);
  view.unmount();
  other.close();
  client.clear();
});

it("a tab that is looked at again reads its page at once, not at the first message of the server", async () => {
  vi.stubGlobal("BroadcastChannel", undefined);
  vi.spyOn(document, "hasFocus").mockReturnValue(true);
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  vi.stubGlobal("fetch", async () => new Response(new ReadableStream({}))); // open, and silent
  const client = new QueryClient();
  const invalidate = vi.spyOn(client, "invalidateQueries");
  const view = renderHook(() => useLiveStatus(), {
    wrapper: ({ children }) => <QueryClientProvider client={client}><EventsProvider>{children}</EventsProvider></QueryClientProvider>,
  });
  hidden.mockReturnValue(true);
  document.dispatchEvent(new Event("visibilitychange"));
  await act(() => vi.advanceTimersByTimeAsync(20_000));
  invalidate.mockClear();
  hidden.mockReturnValue(false);
  document.dispatchEvent(new Event("visibilitychange"));
  await act(() => vi.advanceTimersByTimeAsync(200));
  expect(view.result.current).toBe("polling");
  expect(invalidate.mock.calls.filter(([filter]) => filter?.queryKey?.[0] === "board")).toHaveLength(1);
  view.unmount();
  client.clear();
});

it("a tab that takes over keeps quiet about what another one had, also when that one was closed", () => {
  const open = tabs();
  const room = vi.fn();
  const make = (id: string, visible: () => boolean) => {
    const state = { active: false };
    return { state, control: createCoordinator({ channel: open(), id, visible, onStream: (on) => { state.active = on; }, onRoom: room }) };
  };
  let shown = true;
  const first = make("0", () => shown), second = make("1", () => false);
  first.control.setLive(true);
  first.control.handled(7);
  expect(second.state.active).toBe(false);
  first.control.leave(); // pagehide: nothing else of the page runs
  shown = false;
  first.control.announceFocus(); // the browser still says "hidden" afterwards
  expect(second.state.active).toBe(true);
  expect(room).toHaveBeenCalledTimes(1);
  expect([7, 8].map(second.control.isNews)).toEqual([false, true]);
  second.control.setLive(true);
  second.control.handled(9);
  shown = true;
  first.control.back(); // kept by the browser, and shown again
  expect(first.state.active).toBe(true);
  expect(second.state.active).toBe(false);
  expect(first.control.isNews(9)).toBe(false);
  first.control.close();
  second.control.close();
});

it("a tab that closes makes room at once, also when its connection had not said a word yet", () => {
  const open = tabs();
  const onRoom = vi.fn();
  const waiting = createCoordinator({ channel: open(), locks: null, id: "a", onRoom });
  const fresh = createCoordinator({ channel: open(), locks: null, id: "b" });
  expect(onRoom).not.toHaveBeenCalled();
  fresh.leave();
  expect(onRoom).toHaveBeenCalledOnce();
  waiting.close();
  fresh.close();
});

/* A deploy gives such a 502. The person works in another window and does not click here. */
it.each([
  ["a page that polls and fails later", 30_000, 3],
  ["a page that polls, opened behind another window", 30_000, 1],
  ["a page that does not poll, opened behind another window", false, 1],
] as const)("in a window that is only in view one failed read is tried again: %s", async (_, refetchInterval, fails) => {
  vi.stubGlobal("BroadcastChannel", undefined);
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  vi.spyOn(document, "hasFocus").mockReturnValue(false);
  vi.stubGlobal("fetch", async () => new Response(new ReadableStream({ start(c) { c.enqueue(beat); } })));
  let reads = 0;
  const read = async () => { if (++reads === fails) throw new Error("502"); return reads; };
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: 5_000, retryDelay: 1_000 } } });
  const view = renderHook(() => useQuery({ queryKey: ["page"], queryFn: read, refetchInterval }), {
    wrapper: ({ children }) => <QueryClientProvider client={client}><EventsProvider>{children}</EventsProvider></QueryClientProvider>,
  });
  await act(() => vi.advanceTimersByTimeAsync(2_000));
  if (fails === 1) expect(view.result.current.data).toBe(2);
  await act(() => vi.advanceTimersByTimeAsync(600_000));
  expect(reads).toBe(refetchInterval ? 7 : 2); // five slow rounds, the first read and the second try
  expect(view.result.current).toMatchObject({ data: reads, fetchStatus: "idle" });
  view.unmount();
  client.clear();
});

it.each([false, true])("a window that gets its connection back does not show again what another one showed (that one closed: %s)", (closes) => {
  const open = tabs();
  const a = createCoordinator({ channel: open(), locks: null, id: "a" });
  const b = createCoordinator({ channel: open(), locks: null, id: "b" });
  a.setLive(true);
  a.handled(1);
  b.setLive(true);
  a.setLive(false);
  b.handled(3);
  if (closes) b.leave();
  else b.announceFocus();
  a.setLive(true);
  expect([2, 3, 4].map(a.isNews)).toEqual([false, false, true]);
  a.close();
  b.close();
});

it.each([
  ["a Scheduled page shows and drops that the scheduler is unavailable", scheduledKeys.project("alpha")],
  ["a thread that was only just open misses nothing, an erased text neither", threadKeys.one("th_1")],
])("what stays open is read again when the server comes back: %s", async (_, queryKey) => {
  vi.stubGlobal("BroadcastChannel", undefined);
  vi.spyOn(document, "hasFocus").mockReturnValue(true);
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  restricted = false;
  let server: ReadableStreamDefaultController | undefined;
  vi.stubGlobal("fetch", async () => new Response(new ReadableStream({ start(c) { server = c; c.enqueue(beat); } })));
  let unavailable = false;
  const client = new QueryClient();
  const view = renderHook(() => useQuery({ queryKey, queryFn: () => ({ unavailable }) }).data?.unavailable, {
    wrapper: ({ children }) => <QueryClientProvider client={client}><EventsProvider>{children}</EventsProvider></QueryClientProvider>,
  });
  await act(() => vi.advanceTimersByTimeAsync(1_000));
  for (const now of [true, false]) {
    unavailable = now;
    await act(() => vi.advanceTimersByTimeAsync(500));
    expect(view.result.current).toBe(!now); // nobody told the page yet
    server?.close();
    await act(() => vi.advanceTimersByTimeAsync(5_000));
    expect(view.result.current).toBe(now);
  }
  view.unmount();
  client.clear();
});

it("a page whose connection broke before its first sign of life reads its thread again when there is one", async () => {
  vi.stubGlobal("BroadcastChannel", undefined);
  vi.spyOn(document, "hasFocus").mockReturnValue(true);
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  restricted = false;
  let tries = 0, text = "An odd word";
  vi.stubGlobal("fetch", async () => { if (++tries === 1) throw new TypeError("no connection"); return new Response(new ReadableStream({ start(c) { c.enqueue(beat); } })); });
  const client = new QueryClient();
  const view = renderHook(() => useQuery({ queryKey: threadKeys.one("th_1"), queryFn: () => ({ text }) }).data?.text, {
    wrapper: ({ children }) => <QueryClientProvider client={client}><EventsProvider>{children}</EventsProvider></QueryClientProvider>,
  });
  await act(() => vi.advanceTimersByTimeAsync(500));
  text = "erased";
  expect(view.result.current).toBe("An odd word");
  await act(() => vi.advanceTimersByTimeAsync(5_000));
  expect([tries, view.result.current]).toEqual([2, "erased"]);
  view.unmount();
  client.clear();
});

it("reads the agent write boundary again when the project roles go on or off", () => {
  const told = (key: string) => invalidationsFor({ type: "feature.updated", project: null, payload: { key } } as unknown as Envelope);
  expect(told("roles_enforced")).toContainEqual(featureKeys.global("agent_write_boundary"));
  expect(told("roles_enforced")).toContainEqual(rolesSwitchKey);
  expect(told("agent_write_boundary")).toContainEqual(rolesReadyKey);
  expect(told("bubbles")).not.toContainEqual(featureKeys.global("agent_write_boundary"));
});
