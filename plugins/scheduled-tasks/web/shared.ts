/* Small things the desktop and the phone pages of the Scheduled tab share (CL-497 S6/S7). */
import { formatFuture, type ScheduledProduce, type ScheduledTasksResponse, useT } from "@crewhub/plugin-sdk/pages";

/* Literal keys (no template), so the i18n key check sees each one. */
export const PRODUCE_LABEL: Record<ScheduledProduce, string> = { ticket: "scheduled.produce.ticket", report: "scheduled.produce.report", chat: "scheduled.produce.chat" };

/** A moment in the install's zone ("Tomorrow 09:00", "Fri 13 Nov, 09:00"), the SERVER's zone, which is not the browser's. */
export function useWhen(zone: string) {
  const { t } = useT();
  return (iso: string | null) => (iso ? formatFuture(t, iso, { zone }) : "");
}

/** A failed scheduler keeps its due time for recovery. The brake skips due slots.
    Neither state can promise when a task will actually start. */
export function scheduledTiming(t: ReturnType<typeof useT>["t"], list: Pick<ScheduledTasksResponse, "zone" | "schedulerUnavailable" | "paused"> | undefined) {
  const unavailable = list?.schedulerUnavailable;
  const brake = list?.paused;
  const notice = unavailable
    ? t(brake ? "scheduled.unavailablePaused" : "scheduled.unavailable")
    : brake ? t("scheduled.paused") : null;
  const waiting = !list || unavailable || brake;
  return {
    notice,
    noticeId: unavailable ? "scheduled-unavailable" : "scheduled-paused",
    zone: t(waiting ? "scheduled.zoneOnly" : "scheduled.zone", { zone: list?.zone ?? "UTC" }),
    next: (when: string) => when ? t(waiting ? "scheduled.card.slot" : "scheduled.card.next", { when }) : t("scheduled.card.next.none"),
    proposal: (name: string) => t(waiting ? "scheduled.form.proposalHeld" : "scheduled.form.proposal", { name }),
    empty: t(waiting ? "scheduled.runs.none" : "scheduled.runs.empty"),
  };
}
