/* Small helpers of the Scheduled tab (CL-497 S6): the quarter-hour times of the form, the next run in words, the templates. No state, no fetch. */
import { type ScheduledProduce, type ScheduleSpec } from "@crewhub/plugin-sdk/pages";

export const TIMES: string[] = Array.from({ length: 96 }, (_, i) => `${String(Math.floor(i / 4)).padStart(2, "0")}:${String((i % 4) * 15).padStart(2, "0")}`);
export const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"] as const;
export const KINDS = ["every_minutes", "every_hours", "daily", "weekdays", "weekly"] as const;

/** A new schedule of a kind, keeping the time and the number the person already chose. */
export function scheduleOf(kind: ScheduleSpec["kind"], was?: ScheduleSpec): ScheduleSpec {
  const at = was && "at" in was ? was.at : "09:00";
  const n = was && "n" in was ? was.n : kind === "every_minutes" ? 5 : 1;
  if (kind === "every_minutes") return { kind, n: Math.min(Math.max(n, 1), 59) };
  if (kind === "every_hours") return { kind, n: Math.min(Math.max(n, 1), 24) };
  if (kind === "weekly") return { kind, day: was && "day" in was ? was.day : "mon", at };
  return { kind, at };
}

export interface TaskTemplate {
  id: "daily" | "weekly" | "stalled" | "release";
  schedule: ScheduleSpec;
  mayProduce: ScheduledProduce[];
}
/* The four starting points of the note (section 9): each fills the form, nothing is saved without a click. The words are in i18n (`scheduled.template.<id>.*`). */
export const TEMPLATES: TaskTemplate[] = [
  { id: "daily", schedule: { kind: "weekdays", at: "09:00" }, mayProduce: ["report"] },
  { id: "weekly", schedule: { kind: "weekly", day: "mon", at: "09:00" }, mayProduce: ["report", "chat"] },
  { id: "stalled", schedule: { kind: "every_hours", n: 4 }, mayProduce: ["chat"] },
  { id: "release", schedule: { kind: "weekly", day: "fri", at: "15:00" }, mayProduce: ["report"] },
];
