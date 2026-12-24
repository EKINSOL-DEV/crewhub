/* NDJSON event stream (PLAN §3): GET /api/events/stream, read with fetch + ReadableStream.
   Contract: a request without `after` starts live at the server's current seq (no history); with `after` it replays
   `seq > after`. 410 cursor_expired = refetch everything (onResync) and reconnect without `after`.
   `NdjsonParser` splits lines across chunks; `followStream` reconnects with `after=<last seq>` and backs off. CL-406: a heartbeat carries `cursor`, an opaque sealed token; it is sent back as `cursor=`
   (instead of `after`) while no event came after the point it was made at, so a reconnect resumes at an exact "now" on a stream whose `seq` cannot advance (filtered, hidden rows). `after` stays the fallback.
   A 404/401/403 means "no stream here (yet)": followStream reports `polling` and retries slowly, never throws. */
import { sessionLost } from "./client";
import type { Envelope, Heartbeat } from "./types";

export type StreamMessage = Envelope | Heartbeat;
export type StreamStatus = "live" | "polling" | "limited";

/* Splits a byte or text stream into JSON values. A line split over two chunks is joined; blank and malformed
   lines are skipped (a broken line must not kill the stream). */
export class NdjsonParser {
  private buf = "";
  private readonly decoder = new TextDecoder();

  push(chunk: Uint8Array | string): unknown[] {
    this.buf += typeof chunk === "string" ? chunk : this.decoder.decode(chunk, { stream: true });
    const out: unknown[] = [];
    let nl = this.buf.indexOf("\n");
    while (nl >= 0) {
      const line = this.buf.slice(0, nl).trim();
      this.buf = this.buf.slice(nl + 1);
      if (line) this.parseLine(line, out);
      nl = this.buf.indexOf("\n");
    }
    return out;
  }

  /* End of stream: a last line without a newline still counts. */
  end(): unknown[] {
    const out: unknown[] = [];
    const rest = (this.buf + this.decoder.decode()).trim();
    this.buf = "";
    if (rest) this.parseLine(rest, out);
    return out;
  }

  private parseLine(line: string, out: unknown[]) {
    try {
      out.push(JSON.parse(line));
    } catch {
      /* skip */
    }
  }
}

export function toMessage(value: unknown): StreamMessage | null {
  if (!value || typeof value !== "object") return null;
  const m = value as Partial<StreamMessage>;
  if (m.v !== 1 || typeof m.type !== "string" || typeof m.seq !== "number") return null;
  return m as StreamMessage;
}

export const isHeartbeat = (m: StreamMessage): m is Heartbeat => m.type === "heartbeat";

/* A hand on a running followStream (CL-488). iOS freezes a home-screen web app in the background: the connection dies but the
   idle timer is frozen with it, so after the return the stream looks live for up to idleMs. The caller uses this on return. */
export interface StreamControl {
  /** Yield the slot to another tab without discarding the local replay position. */
  setPaused(paused: boolean): void;
  /** End the wait for a free slot: a press on the button, a tab that gave its slot up, a return to this tab. Such a try is not one more refusal. */
  retry(): void;
  /* Drop the current connection at once and connect again (after=<last seq> / the sealed cursor): no backoff, nothing is lost. */
  reconnect(): void;
  /* reconnect(), but only when the last byte is older than idleMs by the wall clock (the timer may never have fired). True if it did. */
  reconnectIfStale(): boolean;
}

export interface FollowOptions {
  signal: AbortSignal;
  onEvent: (e: Envelope) => void;
  onStatus?: (s: StreamStatus) => void;
  /* Called when the server no longer has our cursor (410): the caller should refetch everything. */
  onResync?: () => void;
  /** CL-853 S3: the stream answered 403 (a person marked restricted since: the server refuses the stream). The caller reloads who is signed in. */
  onForbidden?: () => void;
  after?: number | null;
  url?: string;
  fetchFn?: typeof fetch;
  /* No bytes for this long (three missed heartbeats) = a dead connection: reconnect. */
  idleMs?: number;
  /* Wait before retrying when the stream does not exist or is not allowed. */
  unavailableMs?: number;
  sleep?: (ms: number, signal: AbortSignal) => Promise<void>;
  random?: () => number;
  /* Receives the StreamControl once, before the first connect. */
  onControl?: (c: StreamControl) => void;
  /* Wall clock (Date.now); a test swaps it. */
  now?: () => number;
}

export const STREAM_URL = "/api/events/stream";
const SEALED = /^[A-Za-z0-9_-]{16,200}$/; // the sealed cursor is opaque URL-safe text; nothing else is ever stored or sent back
/* A broken stream is retried after 1.5 to 3 s (jitter), never at once: on a deploy the old web is still answering while the
   API restarts, and an instant retry meets that gap as a 502 in the browser console (CL-378). Repeated failures double it. */
export const RECONNECT_MIN_MS = 1_500;
const BACKOFF_MAX_MS = 30_000;

export function reconnectDelay(failures: number, random: () => number = Math.random): number {
  return Math.min(BACKOFF_MAX_MS, RECONNECT_MIN_MS * 2 ** Math.max(0, failures - 1) * (1 + random()));
}

export function abortableSleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) return resolve();
    const done = () => {
      clearTimeout(timer);
      signal.removeEventListener("abort", done);
      resolve();
    };
    const timer = setTimeout(done, ms);
    signal.addEventListener("abort", done);
  });
}

type Outcome = "ended" | "unavailable" | "gone" | "error" | { retryAfter: number };

export async function followStream(opts: FollowOptions): Promise<void> {
  const { signal, onEvent } = opts;
  const fetchFn = opts.fetchFn ?? fetch.bind(globalThis);
  const sleep = opts.sleep ?? abortableSleep;
  const random = opts.random ?? Math.random;
  const idleMs = opts.idleMs ?? 45_000;
  const unavailableMs = opts.unavailableMs ?? 120_000;
  let after = opts.after ?? null;
  let cursor: string | null = null; // the newest sealed cursor a heartbeat gave (opaque: never parsed)
  let cursorAfter: number | null = null; // the `after` it was made at: the token is sent back only while that is still the newest position
  let failures = 0;
  let received = false;
  const now = opts.now ?? Date.now;
  let lastByte = now(); // wall clock of the last byte (or of the connect): a frozen timer cannot tell
  let active: AbortController | null = null;
  let paused = false;
  let wake: (() => void) | undefined;
  let retry: AbortController | undefined;
  let refusals = 0;
  let asked = false;
  let limited = false; // what the page was told last
  let kicked = false;
  const control: StreamControl = {
    setPaused: (pause) => {
      if (pause === paused) return;
      paused = pause;
      if (pause) control.reconnect();
      else wake?.();
    },
    retry: () => {
      if (paused || !retry) return;
      asked = true;
      retry.abort();
    },
    reconnect: () => {
      if (!active) return;
      kicked = true;
      active.abort();
    },
    reconnectIfStale: () => {
      if (!active || now() - lastByte <= idleMs) return false;
      control.reconnect();
      return true;
    },
  };
  opts.onControl?.(control);

  const connect = async (): Promise<Outcome> => {
    const ctl = new AbortController();
    active = ctl;
    kicked = false;
    lastByte = now();
    const onAbort = () => ctl.abort();
    signal.addEventListener("abort", onAbort);
    let idle: ReturnType<typeof setTimeout> | undefined;
    const arm = () => {
      clearTimeout(idle);
      lastByte = now();
      idle = setTimeout(() => ctl.abort(), idleMs);
    };
    try {
      arm();
      const base = opts.url ?? STREAM_URL;
      const sep = base.includes("?") ? "&" : "?";
      const qs = cursor !== null && cursorAfter === after ? `${sep}cursor=${encodeURIComponent(cursor)}` : after === null ? "" : `${sep}after=${after}`;
      const res = await fetchFn(base + qs, {
        credentials: "same-origin",
        headers: { Accept: "application/x-ndjson" },
        cache: "no-store", // Firefox lets a second window on the same address wait until the first one ends
        signal: ctl.signal,
      });
      if (ctl.signal.aborted) return "error";
      if (res.status === 429) {
        const seconds = Number(res.headers.get("Retry-After"));
        return { retryAfter: Number.isFinite(seconds) ? seconds * 1000 : 0 };
      }
      if (res.status === 410) return "gone";
      if (res.status === 401) sessionLost();
      if (res.status === 403) opts.onForbidden?.();
      if (res.status === 401 || res.status === 403 || res.status === 404) return "unavailable";
      if (!res.ok || !res.body) return "error";
      received = false;
      if (limited) { // there is a place: not "live" before the first message, but no longer refused either
        limited = false;
        opts.onStatus?.("polling");
      }
      const parser = new NdjsonParser();
      const handle = (values: unknown[]) => {
        for (const v of values) {
          const m = toMessage(v);
          if (!m) continue;
          if (!received) {
            /* "live" means data arrived, not just a 200: a proxy can answer 200 and never stream. */
            received = true;
            failures = 0;
            refusals = 0;
            opts.onStatus?.("live");
          }
          if (after === null || m.seq > after) after = m.seq;
          if (isHeartbeat(m)) {
            if (typeof m.cursor === "string" && SEALED.test(m.cursor)) { cursor = m.cursor; cursorAfter = after; }
          } else onEvent(m);
        }
      };
      const reader = res.body.getReader();
      for (;;) {
        const { done, value } = await reader.read();
        if (ctl.signal.aborted) return "error";
        if (done) break;
        arm();
        handle(parser.push(value));
      }
      handle(parser.end());
      return "ended";
    } catch {
      return "error";
    } finally {
      if (active === ctl) active = null;
      clearTimeout(idle);
      signal.removeEventListener("abort", onAbort);
    }
  };

  while (!signal.aborted) {
    if (paused) {
      await new Promise<void>((resolve) => {
        const resume = () => {
          signal.removeEventListener("abort", resume);
          wake = undefined;
          resolve();
        };
        wake = resume;
        signal.addEventListener("abort", resume);
      });
      continue;
    }
    const outcome = await connect();
    if (signal.aborted) return;
    if (kicked) {
      /* Asked for by the caller (CL-488): connect again at once. Not "live" until the new stream gets its first byte, so the poll covers a replacement that hangs. */
      if (!refusals) opts.onStatus?.("polling");
      continue;
    }
    // Keep an empty 200 or a transient gateway failure from restarting fast retries.
    if (typeof outcome === "object" || (refusals && outcome !== "gone" && outcome !== "unavailable")) {
      const floor = typeof outcome === "object" ? outcome.retryAfter : 0;
      const before = asked ? refusals - 1 : refusals;
      asked = false;
      const delay = Math.min(180_000, Math.max(floor, 15_000 * 2 ** before * (1 + random() / 4)));
      retry = new AbortController();
      const abort = () => retry?.abort();
      signal.addEventListener("abort", abort);
      refusals = before + 1;
      if (!limited) opts.onStatus?.("limited");
      limited = true;
      await sleep(delay, retry.signal);
      signal.removeEventListener("abort", abort);
      retry = undefined;
      continue;
    }
    refusals = 0;
    asked = false;
    limited = false;
    if (outcome === "ended" && received) {
      /* The server ends a stream every 300 s (and on a deploy): reconnect with the cursor after the short backoff, so a
         server that closes at once cannot make a tight loop. */
      await sleep(reconnectDelay(1, random), signal);
      continue;
    }
    opts.onStatus?.("polling");
    if (outcome === "unavailable") {
      await sleep(unavailableMs, signal);
    } else if (outcome === "gone") {
      after = null;
      cursor = null; // the server no longer takes it (410 cursor_expired): refetch and go on without one
      cursorAfter = null;
      opts.onResync?.();
    } else {
      /* Network error, 5xx, or a stream that closed without a single line: back off. */
      failures += 1;
      await sleep(reconnectDelay(failures, random), signal);
    }
  }
}
