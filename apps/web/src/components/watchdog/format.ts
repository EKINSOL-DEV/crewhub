/* Watchdog display helpers: how long a lane has been quiet, from the stall's `quietSince` (the stored value is authoritative;
   `useMinuteNow` re-renders the components that show the age once a minute, so it ages without a refetch). */
import { useSyncExternalStore } from "react";


export const quietMinutes = (quietSince: string, now: number = Date.now()): number => {
  const since = Date.parse(quietSince);
  return Number.isNaN(since) ? 0 : Math.max(0, Math.floor((now - since) / 60_000));
};

/* The global label `awaiting-deploy` (migration 012), matched by id: a project label with the same name is not it. */
export const AWAITING_DEPLOY_LABEL = "lb_awaiting_deploy";

/* One shared minute clock for every stall age on the page (cards, notice, Stalled card): a single 60 s interval while anything
   is subscribed, so "Stalled 41 min" ages without a refetch. */
const TICK_MS = 60_000;
const listeners = new Set<() => void>();
let timer: ReturnType<typeof setInterval> | undefined;
let stamp = Date.now();

function subscribe(cb: () => void): () => void {
  if (listeners.size === 0) {
    stamp = Date.now();
    timer = setInterval(() => {
      stamp = Date.now();
      for (const l of listeners) l();
    }, TICK_MS);
  }
  listeners.add(cb);
  return () => {
    listeners.delete(cb);
    if (listeners.size === 0 && timer !== undefined) {
      clearInterval(timer);
      timer = undefined;
    }
  };
}

/** `Date.now()` as of the last minute tick; changes once a minute while a component uses it. */
export const useMinuteNow = (): number => useSyncExternalStore(subscribe, () => stamp, () => stamp);
