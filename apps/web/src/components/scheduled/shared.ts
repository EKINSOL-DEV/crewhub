/* Small things the desktop and the phone pages of the Scheduled tab share (CL-497 S6/S7). */
import type { ScheduledProduce } from "../../api/types";
import { useT } from "../../i18n";
import { formatFuture } from "../../lib/time";

/* Literal keys (no template), so the i18n key check sees each one. */
export const PRODUCE_LABEL: Record<ScheduledProduce, string> = { ticket: "scheduled.produce.ticket", report: "scheduled.produce.report", chat: "scheduled.produce.chat" };

/** A moment in the install's zone ("Tomorrow 09:00", "Fri 13 Nov, 09:00"), the SERVER's zone, which is not the browser's. */
export function useWhen(zone: string) {
  const { t } = useT();
  return (iso: string | null) => (iso ? formatFuture(t, iso, { zone }) : "");
}
