/* Small things the desktop and the phone pages of the Scheduled tab share (CL-497 S6/S7). */
import { formatFuture, type ScheduledProduce, type ScheduledTaskOut, type ScheduledTasksResponse, useT } from "@crewhub/plugin-sdk/pages";

/* Literal keys (no template), so the i18n key check sees each one. */
export const PRODUCE_LABEL: Record<ScheduledProduce, string> = { ticket: "scheduled.produce.ticket", report: "scheduled.produce.report", chat: "scheduled.produce.chat" };

/** A moment in the install's zone ("Tomorrow 09:00", "Fri 13 Nov, 09:00"), the SERVER's zone, which is not the browser's. */
export function useWhen(zone: string) {
  const { t } = useT();
  return (iso: string | null) => (iso ? formatFuture(t, iso, { zone }) : "");
}

/** A failed scheduler keeps its due time for recovery. The brake skips due slots.
    Neither state can promise when a task will actually start. */
export function scheduledTiming(t: ReturnType<typeof useT>["t"], list: Pick<ScheduledTasksResponse, "zone" | "schedulerUnavailable" | "paused"> & { unanswered?: string[]; tasks?: { id: string; name: string }[] } | undefined) {
  const unavailable = list?.schedulerUnavailable;
  const brake = list?.paused;
  const silent = (list?.tasks ?? []).filter((x) => list?.unanswered?.includes(x.id));
  const notice = unavailable
    ? t(brake ? "scheduled.unavailablePaused" : "scheduled.unavailable")
    : brake ? t("scheduled.paused") : silent.length > 0 ? t("scheduled.unanswered", { names: silent.map((x) => x.name).join(", ") }) : null;
  const waiting = !list || unavailable || brake;
  const some = waiting || silent.length > 0;
  return {
    notice,
    noticeId: unavailable ? "scheduled-unavailable" : brake ? "scheduled-paused" : "scheduled-unanswered",
    zone: t(some ? "scheduled.zoneOnly" : "scheduled.zone", { zone: list?.zone ?? "UTC" }),
    next: (when: string, id?: string) => when ? t(waiting || silent.some((x) => x.id === id) ? "scheduled.card.slot" : "scheduled.card.next", { when }) : t("scheduled.card.next.none"),
    proposal: (name: string) => t(waiting ? "scheduled.form.proposalHeld" : "scheduled.form.proposal", { name }),
    empty: t(some ? "scheduled.runs.none" : "scheduled.runs.empty"),
  };
}

type T = ReturnType<typeof useT>["t"];

/** CL-952: the agent this names was removed. It is still on only when that was before a removal switched it off (CL-943). In the form also that the name is in use again. */
export const removedText = (t: T, task: ScheduledTaskOut, form = false) =>
  !task.agentRemoved ? "" : [t(task.state === "on" ? "scheduled.agentRemoved.on" : "scheduled.agentRemoved", { name: task.agentRemoved.name }), form && task.agentRemoved.again ? t("scheduled.agentRemoved.again") : ""].filter(Boolean).join(". ");

/** The question before a task goes on for a new agent with the name of a removed one. */
export const switchOnWords = (t: T, task: ScheduledTaskOut) =>
  ({ ask: t("scheduled.switchOn.ask", { name: task.agentRemoved?.name ?? "" }), confirm: t("scheduled.switchOn.confirm"), cancel: t("scheduled.switchOn.cancel") });
