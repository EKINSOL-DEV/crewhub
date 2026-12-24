/* Notification preferences and do not disturb (CL-13): the words and the clock of it. The reads and the saves of GET/PATCH /api/me/notifications are in api/me.ts. */
import { useEffect, useState } from "react";
import type { NotificationPrefs, NotifyType } from "../../api/types";
import { formatFuture } from "../../lib/time";

export const NOTIFY_TYPES: readonly NotifyType[] = ["new_ticket", "waiting_on_me", "comment_on_mine", "mention", "status_mine", "agent_done_question", "coordinator_blocked", "agent_action_ambiguous", "agent_action_expired", "access_restriction", "plugin_left_out", "intake"];
/** CL-772: types only the owner can get (the server sends them to nobody else), so nobody else sees their switch. */
export const OWNER_ONLY_TYPES: readonly NotifyType[] = ["coordinator_blocked", "access_restriction"];
/** CL-915: types only an admin can get. */
export const ADMIN_ONLY_TYPES: readonly NotifyType[] = ["plugin_left_out"];
/** The switches a person sees: every type, minus the owner-only ones for anyone but the owner, the admin-only ones for anyone but an admin, and
    Intake for whoever has no page of it. */
export const notifyTypesFor = (isOwner: boolean, isAdmin: boolean, hasIntake: boolean): readonly NotifyType[] =>
  NOTIFY_TYPES.filter((type) => (isOwner || !OWNER_ONLY_TYPES.includes(type)) && (isAdmin || !ADMIN_ONLY_TYPES.includes(type)) && (hasIntake || type !== "intake"));

/** The end of do-not-disturb while it is running; it turns null by itself when the time passes. */
export function useDndUntil(prefs: NotificationPrefs | undefined): Date | null {
  const [, tick] = useState(0);
  const until = prefs?.dndUntil ? new Date(prefs.dndUntil) : null;
  const left = until ? until.getTime() - Date.now() : 0;
  useEffect(() => {
    if (left <= 0) return;
    /* setTimeout tops out at 2^31 ms; a longer wait re-arms itself. */
    const timer = setTimeout(() => tick((n) => n + 1), Math.min(left + 50, 2 ** 31 - 1));
    return () => clearTimeout(timer);
  }, [left]);
  return until && left > 0 ? until : null;
}

/** Tomorrow 08:00 in the browser's time zone. */
export function tomorrowMorning(now = new Date()): Date {
  const d = new Date(now);
  d.setDate(d.getDate() + 1);
  d.setHours(8, 0, 0, 0);
  return d;
}

export const inOneHour = (now = new Date()) => new Date(now.getTime() + 3_600_000);

/** Until when, in a sentence: "09:30" when it ends today, "tomorrow 08:00", else "Fri 13 Nov, 09:00" (24-hour en-GB, the reader's zone). */
export const formatUntil = (t: (key: string, vars?: Record<string, string | number>) => string, until: Date, now = new Date()): string =>
  formatFuture(t, until.toISOString(), { now: now.getTime(), sentence: true });
