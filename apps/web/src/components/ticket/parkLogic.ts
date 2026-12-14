/* CL-159: the times a ticket can be parked until, and what is allowed (the server's limits: 5 minutes to 7 days ahead, a reason of 3 to 300). */
export const MIN_PARK_MS = 5 * 60_000;
export const MAX_PARK_MS = 7 * 24 * 3_600_000;
export const REASON_MIN = 3;
export const REASON_MAX = 300;

/** CL-766: the statuses a park holds in (the server's `PARK_STATUSES`): a Planned ticket that waits is put on hold where it stands. */
export const isParkStatus = (status: string): boolean => status === "planned" || status === "in_progress";

export type ParkPreset = "hour" | "tonight" | "tomorrow" | "days3" | "custom";

/** The end a preset means, from `now` (local time): in an hour, tonight 21:00 (only while it is at least 5 minutes away), tomorrow 09:00, in 3 days. */
export function presetTime(preset: Exclude<ParkPreset, "custom">, now: Date): Date {
  const at = new Date(now);
  if (preset === "hour") return new Date(now.getTime() + 3_600_000);
  if (preset === "days3") return new Date(now.getTime() + 3 * 24 * 3_600_000);
  at.setSeconds(0, 0);
  if (preset === "tonight") at.setHours(21, 0, 0, 0);
  else {
    at.setDate(at.getDate() + 1);
    at.setHours(9, 0, 0, 0);
  }
  return at;
}

/** The presets that make sense now ("tonight" is gone once 21:00 is less than 5 minutes away). */
export function presetsFor(now: Date): Exclude<ParkPreset, "custom">[] {
  const all: Exclude<ParkPreset, "custom">[] = ["hour", "tonight", "tomorrow", "days3"];
  return all.filter((p) => inRange(presetTime(p, now), now));
}

export const inRange = (until: Date, now: Date): boolean => {
  const ahead = until.getTime() - now.getTime();
  return Number.isFinite(ahead) && ahead >= MIN_PARK_MS && ahead <= MAX_PARK_MS;
};

/** `<input type="datetime-local">` value (local, no zone) to a Date, or null for an empty or invalid one. */
export function parseLocal(value: string): Date | null {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value)) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** A Date as the value of a datetime-local input (local time, minutes). */
export function toLocalValue(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** The park holds NOW: the server said so when it was read, and its end is still ahead of the minute clock (an expiry sends no event). */
export const parkHolds = (parked: { active: boolean; until: string } | null | undefined, now: number): boolean => !!parked && parked.active && Date.parse(parked.until) > now;
