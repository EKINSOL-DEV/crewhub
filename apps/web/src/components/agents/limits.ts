/* CL-88: the pure parts of the agent-limit editor. A limit is a whole number from 0 to MAX_LIMIT, or empty for "no limit"
   (the server's `null`); the suggestion is only ever shown, applied by the person's click, never saved by itself. */
export const MAX_LIMIT = 256;

/** The text of the field as the value to save: `null` (empty = no limit), a whole number, or `"invalid"`. */
export function parseLimit(text: string, max = MAX_LIMIT, min = 0): number | null | "invalid" {
  const trimmed = text.trim();
  if (trimmed === "") return null;
  if (!/^\d{1,4}$/.test(trimmed)) return "invalid";
  const n = Number(trimmed);
  return n >= min && n <= max ? n : "invalid";
}

/** What the field starts with for a stored value (anything but a whole number reads as no limit, as the server does). */
export const limitText = (value: unknown): string => (typeof value === "number" && Number.isInteger(value) ? String(value) : "");

/** A limit is reached when something is live up to it. A limit of null never is. */
export const limitReached = (limit: number | null, live: number): boolean => limit !== null && live >= limit;
