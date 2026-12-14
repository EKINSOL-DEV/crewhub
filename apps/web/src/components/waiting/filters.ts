/* Waiting-page filters live in the URL: `project` (slug) and `priority`, each repeatable. The list itself is
   GET /api/me/waiting (every open ticket waiting on me), so the filters apply in the browser. */
import { useCallback, useMemo } from "react";
import { useSearchParams } from "react-router-dom";
import { PRIORITIES, type Priority, type TicketSummary } from "../../api/types";

export interface WaitingFilters {
  project: string[];
  priority: Priority[];
}

export const EMPTY_WAITING_FILTERS: WaitingFilters = { project: [], priority: [] };

export function parseWaitingFilters(params: URLSearchParams): WaitingFilters {
  const priorities = params.getAll("priority");
  return {
    project: [...new Set(params.getAll("project").filter(Boolean))],
    priority: PRIORITIES.filter((p) => priorities.includes(p)),
  };
}

export function applyWaitingFilters(base: URLSearchParams, f: WaitingFilters): URLSearchParams {
  const next = new URLSearchParams(base);
  next.delete("project");
  next.delete("priority");
  for (const v of [...f.project].sort()) next.append("project", v);
  for (const v of PRIORITIES.filter((p) => f.priority.includes(p))) next.append("priority", v);
  return next;
}

export const hasWaitingFilters = (f: WaitingFilters) => f.project.length + f.priority.length > 0;

export const knownProjects = (f: WaitingFilters, slugs: string[]): WaitingFilters => ({ ...f, project: f.project.filter((s) => slugs.includes(s)) });

export const filterWaiting = (tickets: TicketSummary[], f: WaitingFilters) =>
  tickets.filter((k) => (f.project.length === 0 || f.project.includes(k.project.slug)) && (f.priority.length === 0 || f.priority.includes(k.priority)));

export function useWaitingFilters() {
  const [params, setParams] = useSearchParams();
  const filters = useMemo(() => parseWaitingFilters(params), [params]);
  const setFilters = useCallback((next: WaitingFilters) => setParams((cur) => applyWaitingFilters(cur, next), { replace: true }), [setParams]);
  return { filters, setFilters };
}
