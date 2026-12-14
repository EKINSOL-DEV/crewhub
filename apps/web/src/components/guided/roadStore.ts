/* CL-419: where the person is on the road after step 3, kept in this browser (the app's own window): the stage, the lead that was made, what the assistant was started with (the lead
   runs the same program), and whether "Later" was chosen. Nothing here is a secret or a decision the server needs: a cleared store only sends the person back to the card they were on. */
import { useCallback, useSyncExternalStore } from "react";

export type Stage = "project" | "making" | "task";
export interface RoadState {
  stage?: Stage;
  lead?: { slug: string; key: string; name: string; project: string; drafts?: { created: number; skipped: { name: string; reason: string }[] } };
  choice?: { kind: string; model: string; effort: string };
  later?: boolean;
  taskDone?: boolean;
}
const KEY = "crewhub.road";
const listeners = new Set<() => void>();

function read(): string {
  try { return window.localStorage.getItem(KEY) ?? "{}"; } catch { return "{}"; }
}
let cache = read();
export function parseRoad(text: string): RoadState {
  try {
    const v: unknown = JSON.parse(text);
    return v !== null && typeof v === "object" && !Array.isArray(v) ? (v as RoadState) : {};
  } catch { return {}; }
}
export function writeRoad(patch: Partial<RoadState>) {
  cache = JSON.stringify({ ...parseRoad(cache), ...patch });
  try { window.localStorage.setItem(KEY, cache); } catch { /* a private window: the state lives for this page only */ }
  listeners.forEach((l) => l());
}
const subscribe = (l: () => void) => { listeners.add(l); return () => void listeners.delete(l); };

/** The road's state; `set` merges a patch. */
export function useRoad(): [RoadState, (patch: Partial<RoadState>) => void] {
  const text = useSyncExternalStore(subscribe, () => cache, () => "{}");
  return [parseRoad(text), useCallback((patch: Partial<RoadState>) => writeRoad(patch), [])];
}
