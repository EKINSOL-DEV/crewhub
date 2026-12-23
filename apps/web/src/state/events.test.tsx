import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { EventsProvider, useLiveStatus, useRetryStream } from "./events";
import { createCoordinator } from "./notifier";

let restricted = false;
vi.mock("./session", () => ({ useSession: () => ({ status: "authed", principal: { id: "reader", restricted } }) }));

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it("stops polling when limited, retries on request and catches up once on live data", async () => {
  vi.stubGlobal("BroadcastChannel", undefined);
  vi.spyOn(document, "hasFocus").mockReturnValue(true);
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const client = new QueryClient();
  const invalidate = vi.spyOn(client, "invalidateQueries");
  const request = vi.fn(async () => new Response(null, { status: 429 }));
  vi.stubGlobal("fetch", request);
  restricted = true;
  const view = renderHook(() => ({ live: useLiveStatus(), retry: useRetryStream() }), {
    wrapper: ({ children }) => <QueryClientProvider client={client}><EventsProvider>{children}</EventsProvider></QueryClientProvider>,
  });
  expect(request).not.toHaveBeenCalled();
  restricted = false;
  view.rerender();
  await act(() => vi.advanceTimersByTimeAsync(90_000));
  expect(view.result.current.live).toBe("limited");
  expect(request).toHaveBeenCalledTimes(3);
  expect(invalidate).not.toHaveBeenCalled();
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
