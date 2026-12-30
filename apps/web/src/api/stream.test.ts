import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { followStream, reconnectDelay, RECONNECT_MIN_MS, type StreamControl } from "./stream";

const line = (seq: number) => `${JSON.stringify({ v: 1, type: "heartbeat", seq })}\n`;

function body(text: string): Response {
  const bytes = new TextEncoder().encode(text);
  return new Response(new ReadableStream({ start: (c) => { c.enqueue(bytes); c.close(); } }), { status: 200 });
}

describe("stream reconnect (CL-378)", () => {
  it("waits at least the backoff after a stream error, and again before the next connect", async () => {
    const ctl = new AbortController();
    const calls: string[] = [];
    const waits: number[] = [];
    const fetchFn = (async () => {
      calls.push("connect");
      if (calls.length === 1) throw new TypeError("network"); // the deploy: the stream breaks
      if (calls.length === 2) return new Response("bad gateway", { status: 502 });
      ctl.abort();
      return body(line(1));
    }) as unknown as typeof fetch;
    const sleep = async (ms: number) => {
      waits.push(ms);
      expect(calls.length).toBe(waits.length); // the sleep sits between two connects
    };
    await followStream({ signal: ctl.signal, onEvent: () => {}, fetchFn, sleep, random: () => 0 });
    expect(waits[0]).toBeGreaterThanOrEqual(RECONNECT_MIN_MS);
    expect(waits[1]).toBeGreaterThanOrEqual(waits[0]);
    expect(calls).toHaveLength(3);
  });

  it("jitters between 1.5 and 3 s for the first retry and doubles after", () => {
    expect(reconnectDelay(1, () => 0)).toBe(1_500);
    expect(reconnectDelay(1, () => 0.999)).toBeLessThan(3_000);
    expect(reconnectDelay(2, () => 0)).toBe(3_000);
    expect(reconnectDelay(20, () => 0.5)).toBe(30_000);
  });
});

it("asks every time without the browser's cache: in Firefox a second window on the same address waits until the first one ends", async () => {
  const ctl = new AbortController();
  const asked: (RequestCache | undefined)[] = [];
  const fetchFn = (async (_url: string, init: RequestInit) => {
    asked.push(init.cache);
    if (asked.length === 2) ctl.abort();
    return body(line(1));
  }) as unknown as typeof fetch;
  await followStream({ signal: ctl.signal, onEvent: () => {}, fetchFn, sleep: async () => {}, random: () => 0 });
  expect(asked).toEqual(["no-store", "no-store"]);
});

describe("the sealed cursor (CL-406)", () => {
  const beat = (seq: number, cursor?: string) => `${JSON.stringify({ v: 1, type: "heartbeat", seq, ts: "t", ...(cursor ? { cursor } : {}) })}\n`;
  const event = (seq: number) => `${JSON.stringify({ v: 1, type: "ticket.updated", seq, ts: "t", payload: {}, recipientIds: [] })}\n`;
  const TOKEN = btoa("foobarbazqux1234567890-_abc");

  async function connects(responses: Response[], opts: { after?: number } = {}): Promise<string[]> {
    const ctl = new AbortController();
    const urls: string[] = [];
    let n = 0;
    const fetchFn = (async (url: string) => {
      urls.push(String(url));
      const res = responses[n++];
      if (n >= responses.length) ctl.abort();
      return res;
    }) as unknown as typeof fetch;
    await followStream({ signal: ctl.signal, onEvent: () => {}, onResync: () => urls.push("RESYNC"), fetchFn, sleep: async () => {}, random: () => 0, ...opts });
    return urls;
  }

  it("sends the newest heartbeat's cursor back instead of after, only while no event came after it; after is the fallback", async () => {
    const urls = await connects([body(beat(7, TOKEN)), body(beat(7, TOKEN) + event(9)), body(beat(9))]);
    expect(urls[0]).toBe("/api/events/stream"); // live at the start: neither
    expect(urls[1]).toBe(`/api/events/stream?cursor=${TOKEN}`); // the heartbeat was the newest thing: the sealed cursor
    expect(urls[2]).toBe("/api/events/stream?after=9"); // an event came after it: the integer position is the exact one
  });

  it("never sends what is not a sealed cursor, and on 410 forgets it and goes on without one", async () => {
    const gone = new Response("{}", { status: 410 });
    const urls = await connects([body(beat(3, "not a token!")), body(beat(3, TOKEN)), gone, body(beat(4))]);
    expect(urls[1]).toBe("/api/events/stream?after=3"); // a malformed cursor is ignored
    expect(urls[2]).toBe(`/api/events/stream?cursor=${TOKEN}`);
    expect(urls.slice(3)).toEqual(["RESYNC", "/api/events/stream"]); // cursor_expired: resync, then live without a cursor
  });

  it("waits progressively for a slot, keeps the cursor and resets only after receiving data", async () => {
    const ctl = new AbortController();
    const urls: string[] = [];
    const waits: number[] = [];
    const states: string[] = [];
    const refused = () => new Response(null, { status: 429, headers: { "Retry-After": "5" } });
    const responses = [
      body(beat(3, TOKEN)), refused(), refused(), body(""), refused(), refused(), refused(),
      body(event(5)), refused(), new Response(null, { status: 410 }), new Response(null, { status: 403 }),
    ];
    await followStream({
      signal: ctl.signal, onEvent: () => {}, random: () => 0,
      onStatus: (s) => states.push(s), onResync: () => states.push("resync"), onForbidden: () => states.push("forbidden"),
      fetchFn: async (url) => { urls.push(String(url)); return responses.shift()!; },
      sleep: async (ms) => { waits.push(ms); if (!responses.length) ctl.abort(); },
    });
    expect(waits).toEqual([1_500, 15_000, 30_000, 60_000, 120_000, 180_000, 180_000, 1_500, 15_000, 120_000]);
    // "polling" after "limited": there is a place, and no word yet (once it stayed empty)
    expect(states).toEqual(["live", "limited", "polling", "limited", "polling", "live", "limited", "polling", "resync", "forbidden", "polling"]);
    expect(urls.slice(1, 8)).toEqual(Array(7).fill(`/api/events/stream?cursor=${TOKEN}`));
    expect(urls.slice(-3)).toEqual(["/api/events/stream?after=5", "/api/events/stream?after=5", "/api/events/stream"]);
  });
});

it("a try that was asked for is not one more refusal", async () => {
  const ctl = new AbortController();
  const waits: number[] = [];
  let control!: StreamControl;
  await followStream({
    signal: ctl.signal, onEvent: () => {}, random: () => 0, onControl: (c) => (control = c),
    fetchFn: async () => new Response(null, { status: 429 }),
    sleep: async (ms) => { waits.push(ms); if (waits.length === 2 || waits.length === 3) control.retry(); if (waits.length === 5) ctl.abort(); },
  });
  expect(waits).toEqual([15_000, 30_000, 30_000, 30_000, 60_000]);
});

describe("coming back from the background (CL-488)", () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });
  const beat = (seq: number) => `${JSON.stringify({ v: 1, type: "heartbeat", seq, ts: "t" })}\n`;

  /* A fake server: each connect gets one heartbeat, then the stream stays open (a frozen app never sees it die). */
  function harness(idleMs = 45_000) {
    const statuses: string[] = [];
    const ctl = new AbortController();
    const urls: string[] = [];
    let clock = 1_000_000;
    let control!: StreamControl;
    const fetchFn = (async (url: string, init: RequestInit) => {
      urls.push(String(url));
      const seq = urls.length;
      const stream = new ReadableStream({
        start(c) {
          c.enqueue(new TextEncoder().encode(beat(seq)));
          init.signal?.addEventListener("abort", () => c.error(new DOMException("aborted", "AbortError")));
        },
      });
      if (urls.length >= 3) ctl.abort();
      return new Response(stream, { status: 200 });
    }) as unknown as typeof fetch;
    const done = followStream({
      signal: ctl.signal, onEvent: () => {}, onStatus: (s) => statuses.push(s), fetchFn, idleMs, now: () => clock,
      sleep: async () => { throw new Error("a kicked stream must not back off"); }, random: () => 0,
      onControl: (c) => (control = c),
    });
    const settle = () => vi.advanceTimersByTimeAsync(0);
    return { urls, statuses, done, settle, tick: (ms: number) => (clock += ms), get control() { return control; }, ctl };
  }

  it("reconnect() drops the live stream at once and resumes from the last seq, without backoff", async () => {
    const h = harness();
    await h.settle();
    expect(h.urls).toEqual(["/api/events/stream"]);
    h.control.reconnect();
    await h.settle();
    expect(h.urls[1]).toBe("/api/events/stream?after=1");
    expect(h.statuses).toEqual(["live", "polling", "live"]); // not "live" while the replacement connects
    h.control.setPaused(true);
    await h.settle();
    expect(h.urls).toHaveLength(2);
    h.control.setPaused(false);
    await h.settle();
    expect(h.urls[2]).toBe("/api/events/stream?after=2");
    h.ctl.abort();
    await h.done;
  });

  it("a last byte older than idleMs by the wall clock is reconnected though its timer never fired; a fresh one is left alone", async () => {
    const h = harness(45_000);
    await h.settle();
    h.tick(10_000);
    expect(h.control.reconnectIfStale()).toBe(false);
    await h.settle();
    expect(h.urls).toHaveLength(1);
    h.tick(40_000); // the app was frozen: 50 s by the clock, the setTimeout never ran
    expect(h.control.reconnectIfStale()).toBe(true);
    await h.settle();
    expect(h.urls).toHaveLength(2);
    h.ctl.abort();
    await h.done;
  });
});
