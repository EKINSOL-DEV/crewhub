/* Board and list filters live in the URL query (PLAN §6): assignee, label, priority, kind, state, milestone (each repeatable) and q.
   The same names go to the API (`/api/board/{slug}`, `/api/tickets`), so the URL doubles as the request. */
import { useCallback, useMemo } from "react";
import { useSearchParams } from "react-router-dom";

export interface TicketFilters {
  /** Principal ids, or "none" for unassigned. */
  assignee: string[];
  /** Label names. */
  label: string[];
  priority: string[];
  kind: string[];
  /** Watchdog states: stalled | attention | waiting | deploy | blocked (any of). */
  state: string[];
  /** Milestone ids, or "none" for tickets in no milestone (CL-37). */
  milestone: string[];
  /** How a Done ticket closed (CL-89): "rejected" and/or "none" (done as planned), any of. */
  resolution: string[];
  /** Subtasks (CL-111): "" hides them (the server's default), "include" lists them with the tickets, "only" lists nothing else. */
  subtasks: SubtasksFilter;
  /** Words of plugins on a status (CL-854): `<plugin>:<id>`, any of. */
  pluginStatus: string[];
  q: string;
}

export const SUBTASK_FILTERS = ["include", "only"] as const;
export type SubtasksFilter = "" | (typeof SUBTASK_FILTERS)[number];

export const EMPTY_FILTERS: TicketFilters = { assignee: [], label: [], priority: [], kind: [], state: [], milestone: [], resolution: [], subtasks: "", pluginStatus: [], q: "" };
const MULTI = ["assignee", "label", "priority", "kind", "state", "milestone", "resolution", "pluginStatus"] as const;
export const RESOLUTION_FILTERS = ["none", "rejected"] as const;
export const STATE_FILTERS = ["stalled", "attention", "waiting", "deploy", "blocked"] as const;

const uniq = (xs: string[]) => [...new Set(xs.filter(Boolean))];

export function parseFilters(params: URLSearchParams): TicketFilters {
  return {
    assignee: uniq(params.getAll("assignee")),
    label: uniq(params.getAll("label")),
    priority: uniq(params.getAll("priority")),
    kind: uniq(params.getAll("kind")),
    state: uniq(params.getAll("state")).filter((s) => (STATE_FILTERS as readonly string[]).includes(s)),
    milestone: uniq(params.getAll("milestone")),
    resolution: uniq(params.getAll("resolution")).filter((s) => (RESOLUTION_FILTERS as readonly string[]).includes(s)),
    pluginStatus: uniq(params.getAll("pluginStatus")),
    subtasks: SUBTASK_FILTERS.find((v) => v === params.get("subtasks")) ?? "",
    q: (params.get("q") ?? "").trim(),
  };
}

/* Writes the filters into `base`, keeping every other parameter, in a fixed order so equal filters give equal URLs. */
export function applyFilters(base: URLSearchParams, f: TicketFilters): URLSearchParams {
  const next = new URLSearchParams(base);
  for (const k of [...MULTI, "subtasks", "q"]) next.delete(k);
  for (const k of MULTI) for (const v of uniq(f[k])) next.append(k, v);
  if (f.subtasks) next.set("subtasks", f.subtasks);
  if (f.q.trim()) next.set("q", f.q.trim());
  return next;
}

/* The filter part of an API query string (no leading "?"). */
export const filtersQuery = (f: TicketFilters) => applyFilters(new URLSearchParams(), f).toString();

export const hasFilters = (f: TicketFilters) => MULTI.some((k) => f[k].length > 0) || f.subtasks !== "" || f.q !== "";

export function toggleValue(list: string[], value: string): string[] {
  return list.includes(value) ? list.filter((v) => v !== value) : [...list, value];
}

/* Filters synced to the URL. Changes replace the history entry: filtering is not navigation. */
export function useTicketFilters() {
  const [params, setParams] = useSearchParams();
  const filters = useMemo(() => parseFilters(params), [params]);
  const setFilters = useCallback(
    (next: TicketFilters) => setParams((cur) => applyFilters(cur, next), { replace: true }),
    [setParams],
  );
  return { filters, setFilters, search: params.toString() };
}

/* The assignee filter lists only who has a ticket in this project (unarchived: the Board's and the List's scope), from the
   project's `assigneeCounts`. A selected assignee stays listed even when its count dropped to 0, so it can be cleared.
   People first, then agents; each group by count (most first), then by name. */
export interface Assignable {
  id: string;
  kind: string;
  displayName: string;
}

export function assigneeOptions<P extends Assignable>(principals: readonly P[], counts: Readonly<Record<string, number>>, selected: readonly string[]): (P & { count: number })[] {
  return principals
    .filter((p) => (p.kind === "user" || p.kind === "agent") && ((counts[p.id] ?? 0) > 0 || selected.includes(p.id)))
    .map((p) => ({ ...p, count: counts[p.id] ?? 0 }))
    .sort((a, b) => Number(b.kind === "user") - Number(a.kind === "user") || b.count - a.count || a.displayName.localeCompare(b.displayName));
}
