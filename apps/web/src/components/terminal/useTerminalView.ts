/* The browser side of ONE view of an agent's terminal (CL-532 slice F; docs/notes/cl532-agent-pane-in-the-web.md §3, §5, §8).

   The browser contract: the screen text, the typed line and the lease live ONLY in this hook's memory (React state and refs). Nothing goes to localStorage, sessionStorage, IndexedDB, a service worker cache, the URL or a query cache: the
   calls are plain `request` calls, never a `useQuery`. The view has ONE AbortController and EVERY request it makes (open, read, heartbeat, activity, enable input, a key, a line, the trust answer) carries its signal, so closing, `pagehide`,
   sign-out and the idle end abort whatever is still in flight and nothing pending keeps a typed line. The close message itself is the one call that must outlive the abort: it is a keepalive request with its own short-lived controller
   (cut after 5 s), made BEFORE the view's controller is aborted.

   Ending is local first: a clock of our own runs while the tab is hidden too. After 10 minutes (the server's idle limit) without OWNER activity, and when the tab comes back after a hide longer than the lease (20 s), the screen, the line and
   the lease are dropped here, without waiting for a server refusal. `pagehide` ends the view in ANY state (opening included) and leaves it CLOSED, so a page restored from the back/forward cache starts closed.

   Refresh: every `refreshS` seconds (2) while the tab is visible and the view is open; a hidden tab reads and renews nothing. The view is read-only until the ONE "Enable input" tap (the server decides; `input` in a read says whether it is on). */
import { agentTerminalPath } from "../../api/agents";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, isSessionLost, request } from "../../api/client";

export type Phase = "opening" | "open" | "elsewhere" | "closed" | "failed";
export type Hint = "none" | "trust";
export type KeyWord = "Up" | "Down" | "Enter" | "Escape" | "Tab" | "y" | "n";

interface LeaseOut { lease: string; agent: string; expiresInS: number; idleCloseS: number; refreshS: number }
interface ReadOut { state: "open"; input: boolean; snapshot: { lines: string[]; hint: Hint; at: string; seq: number } | null }

export interface TerminalState {
  phase: Phase;
  lines: string[];
  hint: Hint;
  input: boolean;
  /** why the view ended (a server reason word, or `left` for pagehide), or null */
  reason: string | null;
  /** the server's own sentence for `elsewhere` and `failed` */
  message: string | null;
  /** the server's sentence for the last refused send, as it came */
  refusal: string | null;
  busy: boolean;
}

const EMPTY: TerminalState = { phase: "opening", lines: [], hint: "none", input: false, reason: null, message: null, refusal: null, busy: false };
const HEARTBEAT_MS = 8000; // the lease lasts 20 s from its last heartbeat
const ACTIVITY_GAP_MS = 5000; // the owner's action is reported to the server at most this often
const CLOCK_MS = 1000; // the local idle clock
const CLOSE_CUT_MS = 5000; // the keepalive close message is cut after this
const reasonOf = (e: ApiError): string => (e.detail as { reason?: string | null } | null)?.reason ?? "closed";

export function useTerminalView(agent: string, active: boolean) {
  const [state, setState] = useState<TerminalState>(EMPTY);
  const lease = useRef<string | null>(null);
  const view = useRef<AbortController | null>(null); // the view's ONE controller: every request carries its signal
  const refresh = useRef(2);
  const limits = useRef({ idleMs: 600_000, leaseMs: 20_000 });
  const lastOwner = useRef(0); // the last OWNER action here (a heartbeat is not one)
  const lastReport = useRef(0);
  const base = agentTerminalPath(agent);

  /* The close message: a keepalive request of its own (it must outlive the abort), cut after 5 s. */
  const tell = useCallback((id: string) => {
    const cut = new AbortController();
    const timer = setTimeout(() => cut.abort(), CLOSE_CUT_MS);
    void fetch(`${base}/${encodeURIComponent(id)}/close`, { method: "POST", credentials: "same-origin", keepalive: true, signal: cut.signal, headers: { "Content-Type": "application/json" }, body: "{}" })
      .catch(() => undefined)
      .finally(() => clearTimeout(timer));
  }, [base]);

  /* The view ends: the server is told (when `told` and a lease exists), everything in flight is aborted, and the screen, the lease and the rest are dropped. */
  const end = useCallback((reason: string, told: boolean) => {
    const id = lease.current;
    lease.current = null;
    if (told && id) tell(id);
    view.current?.abort();
    view.current = null;
    setState({ ...EMPTY, phase: "closed", reason });
  }, [tell]);

  const open = useCallback(async (takeOver: boolean) => {
    view.current?.abort();
    const ctl = new AbortController();
    view.current = ctl;
    lastOwner.current = Date.now();
    setState({ ...EMPTY });
    try {
      const got = await request<LeaseOut>("POST", base, { takeOver }, ctl.signal);
      if (ctl.signal.aborted) return;
      lease.current = got.lease;
      refresh.current = Math.max(1, got.refreshS);
      limits.current = { idleMs: Math.max(1, got.idleCloseS) * 1000, leaseMs: Math.max(1, got.expiresInS) * 1000 };
      setState({ ...EMPTY, phase: "open" });
    } catch (e) {
      if (ctl.signal.aborted) return;
      if (isSessionLost(e)) return end("signed_out", false);
      if (e instanceof ApiError && e.code === ("open_elsewhere" as ApiError["code"])) setState({ ...EMPTY, phase: "elsewhere", message: e.message });
      else setState({ ...EMPTY, phase: "failed", message: e instanceof Error ? e.message : null });
    }
  }, [base, end]);

  /* A view exists while the panel is shown: open it, and end it (the server too) when it is not shown any more or the component goes. */
  useEffect(() => {
    if (!active) return;
    void open(false);
    return () => {
      const id = lease.current;
      lease.current = null;
      if (id) tell(id);
      view.current?.abort();
      view.current = null;
    };
  }, [active, open, tell]);

  /* pagehide ends the view in ANY state (opening too) and clears the screen: a page restored from the back/forward cache starts closed. */
  useEffect(() => {
    if (!active) return;
    const leave = () => end("left", true);
    window.addEventListener("pagehide", leave);
    return () => window.removeEventListener("pagehide", leave);
  }, [active, end]);

  const isOpen = state.phase === "open";

  /* The local clock: it runs while the tab is hidden too (a browser slows a hidden tab's timers, so coming back checks again). After the idle limit without owner activity, or after a hide longer than the lease, the view ends HERE. */
  useEffect(() => {
    if (!active || !isOpen) return;
    let hiddenAt: number | null = document.hidden ? Date.now() : null;
    const check = () => {
      if (!lease.current) return;
      const now = Date.now();
      if (now - lastOwner.current >= limits.current.idleMs) end("idle", true);
    };
    const onVisibility = () => {
      if (document.hidden) { hiddenAt = Date.now(); return; }
      const away = hiddenAt === null ? 0 : Date.now() - hiddenAt;
      hiddenAt = null;
      if (away >= limits.current.leaseMs) end("expired", true);  // the lease ran out while the tab was away
      else check();
    };
    const timer = setInterval(check, CLOCK_MS);
    document.addEventListener("visibilitychange", onVisibility);
    return () => { clearInterval(timer); document.removeEventListener("visibilitychange", onVisibility); };
  }, [active, isOpen, end]);

  /* The read loop and the heartbeat: only while the view is open AND the tab is visible. */
  useEffect(() => {
    if (!active || !isOpen) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const signal = view.current?.signal;
    const ended = (e: unknown): boolean => {
      if (isSessionLost(e)) { end("signed_out", false); return true; }
      if (e instanceof ApiError && e.status === 410) { end(reasonOf(e), false); return true; }
      return false;
    };
    const read = async () => {
      const id = lease.current;
      if (stopped || !id || document.hidden) return;
      try {
        const got = await request<ReadOut>("POST", `${base}/${encodeURIComponent(id)}/read`, {}, signal);
        if (stopped || lease.current !== id) return;
        setState((s) => ({ ...s, lines: got.snapshot?.lines ?? s.lines, hint: got.snapshot?.hint ?? "none", input: got.input }));
      } catch (e) {
        if (stopped || signal?.aborted || ended(e)) return;  // a slow_down or a network blip: the next turn asks again
      }
      if (!stopped) timer = setTimeout(() => void read(), refresh.current * 1000);
    };
    const heartbeat = () => {
      const id = lease.current;
      if (stopped || !id || document.hidden) return;
      request("POST", `${base}/${encodeURIComponent(id)}/heartbeat`, {}, signal).catch((e: unknown) => { if (!signal?.aborted) ended(e); });
    };
    const onVisible = () => {
      clearTimeout(timer);
      if (!document.hidden) { heartbeat(); void read(); }
    };
    document.addEventListener("visibilitychange", onVisible);
    const beat = setInterval(heartbeat, HEARTBEAT_MS);
    void read();
    return () => {
      stopped = true;
      clearTimeout(timer);
      clearInterval(beat);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [active, isOpen, base, end]);

  /* The owner's own action (a tap, a key, a typed line) restarts the local idle clock and is reported to the server at most every 5 s (a heartbeat alone is not activity). */
  const touch = useCallback(() => {
    const id = lease.current;
    const now = Date.now();
    if (!id) return;
    lastOwner.current = now;
    if (now - lastReport.current < ACTIVITY_GAP_MS) return;
    lastReport.current = now;
    request("POST", `${base}/${encodeURIComponent(id)}/activity`, {}, view.current?.signal).catch(() => undefined);
  }, [base]);

  /* One send (input on, a key, a line, the trust answer): the server's refusal comes back as its own sentence. */
  const send = useCallback(async (path: "input" | "key" | "text" | "trust", body?: unknown): Promise<boolean> => {
    const id = lease.current;
    const signal = view.current?.signal;
    if (!id || !signal) return false;
    setState((s) => ({ ...s, busy: true, refusal: null }));
    try {
      await request("POST", `${base}/${encodeURIComponent(id)}/${path}`, body ?? {}, signal);
      if (signal.aborted) return false;
      setState((s) => ({ ...s, busy: false, input: path === "input" ? true : s.input }));
      touch();
      return true;
    } catch (e) {
      if (signal.aborted || lease.current !== id) return false;
      if (isSessionLost(e)) { end("signed_out", false); return false; }
      if (e instanceof ApiError && e.status === 410) { end(reasonOf(e), false); return false; }
      setState((s) => ({ ...s, busy: false, refusal: e instanceof Error ? e.message : "" }));
      return false;
    }
  }, [base, end, touch]);

  return {
    state,
    takeOver: () => void open(true),
    close: () => end("closed", true),
    enableInput: () => send("input"),
    key: (key: KeyWord) => send("key", { key }),
    text: (text: string) => send("text", { text }),
    trust: () => send("trust"),
    touch,
  };
}
