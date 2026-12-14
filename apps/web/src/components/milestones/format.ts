/* Small pure helpers of the milestones UI: paths, the progress line, dates, the state machine, the order of a move. */
import type { MilestoneCounts, MilestoneState, MilestoneSummary, Status } from "../../api/types";

type Translate = (key: string, vars?: Record<string, string | number>) => string;

export const milestonesPath = (slug: string) => `/p/${slug}/milestones`;
export const milestonePagePath = (slug: string, ref: string) => `/p/${slug}/milestones/${ref}`;
/** The List filtered on the tickets that are in no milestone. */
export const noMilestonePath = (slug: string) => `/p/${slug}/list?milestone=none`;

/** "80% of 5": the percent and what it counts, always written out (an empty scope reads "0% of 0"). */
export const progressText = (t: Translate, c: Pick<MilestoneCounts, "percent" | "scope">) => t("milestones.progress", { percent: c.percent, scope: c.scope });

export const EMPTY_COUNTS: MilestoneCounts = {
  scope: 0, byStatus: { backlog: 0, planned: 0, in_progress: 0, review: 0, done: 0 }, inFlight: 0, started: 0, completed: 0, percent: 0, held: 0,
};

/* -- dates ----------------------------------------------------------------------------------------------- */

/** Today in a zone's calendar, `YYYY-MM-DD`. The zone is the install's, the one the server sends with every milestone (`MilestoneSummary.zone`, the one Scheduled uses).
    The browser's own Intl does the sum, live (also across midnight on an open page). Only when THIS browser does not know the zone's name (an older browser, a newer zone) it
    uses `serverToday`, the install's day as the server counted it when it answered: stale by at most the page's age, never another zone's day, never a guess. */
export function dayIn(zone: string, serverToday: string, now: Date = new Date()): string {
  try {
    return new Intl.DateTimeFormat("en-CA", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit" }).format(now);
  } catch {
    return serverToday;
  }
}

export const isOpen = (state: MilestoneState) => state === "planned" || state === "active";

/** A past target date on an open milestone. */
export const isOverdue = (m: Pick<MilestoneSummary, "state" | "targetDate" | "zone" | "today">, today: string = dayIn(m.zone, m.today)) =>
  isOpen(m.state) && m.targetDate !== null && m.targetDate < today;

/* -- the state machine (domain/milestones.py `_TRANSITIONS`) ------------------------------------------------- */

export const STATES: readonly MilestoneState[] = ["planned", "active", "done", "cancelled"];
const NEXT: Record<MilestoneState, readonly MilestoneState[]> = {
  planned: ["active", "done", "cancelled"],
  active: ["planned", "done", "cancelled"],
  done: ["active"],
  cancelled: ["active"],
};
export const canBecome = (from: MilestoneState, to: MilestoneState) => from === to || NEXT[from].includes(to);

/* -- order ------------------------------------------------------------------------------------------------------ */

/** `afterId` for moving the row at `index` one place up or down among `ids`; `undefined` when it cannot move that way.
    `null` = to the top. Moving up puts it after the row two above (or on top), moving down after the next row. */
export function moveAfter(ids: readonly string[], index: number, dir: "up" | "down"): string | null | undefined {
  if (index < 0 || index >= ids.length) return undefined;
  if (dir === "up") return index === 0 ? undefined : index === 1 ? null : ids[index - 2];
  return index === ids.length - 1 ? undefined : ids[index + 1];
}

/* -- tickets of a milestone ----------------------------------------------------------------------------- */

/** Status groups: the work in flight first, done last. */
export const STATUS_ORDER: readonly Status[] = ["in_progress", "review", "planned", "backlog", "done"];

export function groupByStatus<T extends { status: Status }>(rows: readonly T[]): { status: Status; rows: T[] }[] {
  return STATUS_ORDER.map((status) => ({ status, rows: rows.filter((r) => r.status === status) })).filter((g) => g.rows.length > 0);
}
