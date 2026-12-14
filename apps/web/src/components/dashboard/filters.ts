/* Activity filters live in the dashboard URL: `project` (slug), `type` (created | comments | status | reports) and `actor`
   (user | agent), each repeatable, plus `system=show` (system entries are hidden unless asked for, except the watchdog's stall and resume rows). Equal filters give
   equal URLs (projects sorted, types and actors in their fixed order). `activityQuery` is the same filter as the API's parameters. */
import { useCallback, useMemo } from "react";
import { useSearchParams } from "react-router-dom";
import type { ActivityType } from "../../api/types";

export type ActorKind = "user" | "agent";

export interface ActivityFilters {
  project: string[];
  type: ActivityType[];
  actor: ActorKind[];
  showSystem: boolean;
}

export const ACTIVITY_TYPES: readonly ActivityType[] = ["created", "comments", "status", "reports"];
export const ACTOR_KINDS: readonly ActorKind[] = ["user", "agent"];
export const EMPTY_ACTIVITY_FILTERS: ActivityFilters = { project: [], type: [], actor: [], showSystem: false };

const only = <T extends string>(values: string[], allowed: readonly T[]) => allowed.filter((a) => values.includes(a));
const uniq = (xs: string[]) => [...new Set(xs.filter(Boolean))];

export function parseActivityFilters(params: URLSearchParams): ActivityFilters {
  return {
    project: uniq(params.getAll("project")),
    type: only(params.getAll("type"), ACTIVITY_TYPES),
    actor: only(params.getAll("actor"), ACTOR_KINDS),
    showSystem: params.get("system") === "show",
  };
}

export function applyActivityFilters(base: URLSearchParams, f: ActivityFilters): URLSearchParams {
  const next = new URLSearchParams(base);
  for (const k of ["project", "type", "actor", "system"]) next.delete(k);
  for (const v of [...f.project].sort()) next.append("project", v);
  for (const v of only(f.type, ACTIVITY_TYPES)) next.append("type", v);
  for (const v of only(f.actor, ACTOR_KINDS)) next.append("actor", v);
  if (f.showSystem) next.set("system", "show");
  return next;
}

export const hasActivityFilters = (f: ActivityFilters) => f.project.length + f.type.length + f.actor.length > 0 || f.showSystem;

/* The API query string (no leading "?"). A system actor filter is never sent: `excludeSystem` covers "hide system". */
export function activityQuery(f: ActivityFilters, cursor?: string | null, limit = 30): string {
  const q = new URLSearchParams({ limit: String(limit) });
  for (const v of f.project) q.append("project", v);
  for (const v of f.type) q.append("types", v);
  for (const v of f.actor) q.append("actorKind", v);
  if (!f.showSystem) q.set("excludeSystem", "true");
  if (cursor) q.set("cursor", cursor);
  return q.toString();
}

/* Filters without the projects the server does not list (a stale or hand-typed URL): they would only 404 the feed. */
export const knownProjects = (f: ActivityFilters, slugs: string[]): ActivityFilters => ({ ...f, project: f.project.filter((s) => slugs.includes(s)) });

export const toggle = <T extends string>(list: T[], value: T): T[] => (list.includes(value) ? list.filter((v) => v !== value) : [...list, value]);

/* Filters synced to the URL; a change replaces the history entry (filtering is not navigation). */
export function useActivityFilters() {
  const [params, setParams] = useSearchParams();
  const filters = useMemo(() => parseActivityFilters(params), [params]);
  const setFilters = useCallback((next: ActivityFilters) => setParams((cur) => applyActivityFilters(cur, next), { replace: true }), [setParams]);
  return { filters, setFilters };
}
