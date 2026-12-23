/* How the app writes a moment (CL-708). ONE module, pure: the same rule for every screen.
   Two kinds of "how long ago":
   - FRESH (updated, last seen, activity, created): `now`, `5m`, `3h`, `6d`; from 7 days a date, `12 Nov`, with the year when it is not this year (`12 Nov 2025`).
   - AGE (a wait, quiet since, stalled since, a lane's age, how long something runs): ALWAYS a count, `20d`, `45d`, never a date.
   In a sentence the same with "ago" (`5m ago`, `on 12 Nov`, `45d ago`). Words and digits are always English (en-GB, 24-hour), never the browser's locale:
   the one map from the UI language to the locale is here. The reader's own time zone is used (the long form, the hover, names it), except where a zone is given (a schedule is in the install's).
   Days (CL-708 3/4): `12 Nov` / `12 Nov 2025` for a day, headings `Today`, `Yesterday`, `Mon 10 Nov`; the short month is written in this file (`Sep`), never taken from the browser's ICU.
   Two more kinds, for an exact moment (CL-708 2/4): a MOMENT (an audit row, a comment, a history row: `18:00` when it is today, else `12 Nov, 18:00`, `12 Nov 2025, 18:00` when it is not
   this year) and a FUTURE moment (until, next run, ends: `Today 18:00`, `Tomorrow 09:00`, else `Fri 13 Nov, 09:00`; in a sentence today is the clock alone and the day word is lower case: "until 18:00", "until tomorrow 09:00"). */
import type { Lang } from "../i18n";

type T = (key: string, vars?: Record<string, string | number>) => string;

/* The one place that maps the UI language to an Intl locale (en shows 24-hour times). */
const LOCALE: Record<Lang, string> = { en: "en-GB" };
export const localeOf = (lang: Lang = "en"): string => LOCALE[lang] ?? LOCALE.en;

export type AgoKind = "fresh" | "age";
/** A fresh time turns into a date from this many days. */
export const FRESH_DAYS = 7;

export interface AgoOptions {
  kind?: AgoKind; // default "fresh"
  sentence?: boolean; // "5m ago" / "on 12 Nov" instead of "5m" / "12 Nov"
  now?: number;
  lang?: Lang;
}

/* The short month names are written here, not taken from Intl: a browser's ICU says "Sept" for September, another "Sep"; the app says "Sep" everywhere. */
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** `12 Nov`, or `12 Nov 2025` when it is not this year (this year = the reader's, at `now`). */
export function shortDay(iso: string, now: number = Date.now()): string {
  const at = new Date(iso);
  const withYear = at.getFullYear() !== new Date(now).getFullYear();
  return `${at.getDate()} ${MONTHS[at.getMonth()]}${withYear ? ` ${at.getFullYear()}` : ""}`;
}

/** How long ago, in the one form for the kind (see the top). "" for a time that is not a time; a moment ahead of `now` reads as "now". */
export function formatAgo(t: T, iso: string, { kind = "fresh", sentence = false, now = Date.now() }: AgoOptions = {}): string {
  const ms = now - new Date(iso).getTime();
  if (!Number.isFinite(ms)) return "";
  const min = Math.floor(ms / 60_000);
  const p = sentence ? "time.ago." : "time.";
  if (min < 1) return t(`${p}now`);
  if (min < 60) return t(`${p}minutes`, { n: min });
  const h = Math.floor(min / 60);
  if (h < 24) return t(`${p}hours`, { n: h });
  const d = Math.floor(h / 24);
  if (kind === "fresh" && d >= FRESH_DAYS) return sentence ? t("time.ago.date", { date: shortDay(iso, now) }) : shortDay(iso, now);
  return t(`${p}days`, { n: d });
}

/** The exact moment, long, for a hover: `Thu 12 Nov 2026, 18:04 (GMT+1)`. "" for a time that is not a time. */
export function formatLong(iso: string, lang: Lang = "en", zone?: string): string {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "";
  const parts = new Intl.DateTimeFormat(localeOf(lang), {
    timeZone: zone, weekday: "short", day: "numeric", month: "numeric", year: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZoneName: "short",
  }).formatToParts(at);
  const of = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
  return `${of("weekday")} ${Number(of("day"))} ${MONTHS[Number(of("month")) - 1]} ${of("year")}, ${of("hour")}:${of("minute")} (${of("timeZoneName")})`;
}

/** A calendar day (`YYYY-MM-DD`) in words: `20 November 2026`. */
export const formatDayInFull = (day: string, lang: Lang = "en"): string =>
  new Intl.DateTimeFormat(localeOf(lang), { timeZone: "UTC", day: "numeric", month: "long", year: "numeric" }).format(new Date(`${day}T00:00:00Z`));

export interface MomentOptions {
  now?: number;
  lang?: Lang;
  zone?: string; // an IANA zone; default the reader's own
  day?: "auto" | "always"; // MOMENT only: "always" keeps the day even for today ("13 Nov, 18:00"), for a place read carefully that can stay open over midnight
  sentence?: boolean; // FUTURE only: in the middle of a sentence ("until 18:00", "until tomorrow 09:00")
}

/** The calendar day (`YYYY-MM-DD`), the clock (`HH:MM`) and the year of a moment in a zone (24-hour, whatever the browser's locale). */
function partsIn(at: Date, zone: string | undefined, lang: Lang) {
  const o = Object.fromEntries(
    new Intl.DateTimeFormat(localeOf(lang), { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" })
      .formatToParts(at)
      .map((p) => [p.type, p.value]),
  );
  return { day: `${o.year}-${o.month}-${o.day}`, clock: `${o.hour}:${o.minute}`, year: o.year };
}

/** `12 Nov`, `Fri 12 Nov`, with the year when the moment's year is not the reader's at `now`. */
function dayLabel(at: Date, zone: string | undefined, lang: Lang, withYear: boolean, weekday: boolean): string {
  const parts = new Intl.DateTimeFormat(localeOf(lang), {
    timeZone: zone, day: "numeric", month: "numeric", ...(weekday ? { weekday: "short" } : {}), ...(withYear ? { year: "numeric" } : {}),
  }).formatToParts(at);
  const of = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
  return [weekday ? of("weekday") : "", String(Number(of("day"))), MONTHS[Number(of("month")) - 1], withYear ? of("year") : ""].filter(Boolean).join(" ");
}

/** The pieces of an exact moment: is it today, the day (`12 Nov`, `12 Nov 2025`) and the clock. null for a time that is not a time. */
function momentParts(iso: string, now: number, lang: Lang, zone: string | undefined) {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return null;
  const a = partsIn(at, zone, lang);
  const n = partsIn(new Date(now), zone, lang);
  return { today: a.day === n.day, day: dayLabel(at, zone, lang, a.year !== n.year, false), clock: a.clock };
}

/** An exact moment: `18:00` when it is today, else `12 Nov, 18:00` (`12 Nov 2025, 18:00` when it is not this year); with `day: "always"` the day is there for today too. "" for a time that is not a time. */
export function formatMoment(iso: string, { now = Date.now(), lang = "en", zone, day = "auto" }: MomentOptions = {}): string {
  const m = momentParts(iso, now, lang, zone);
  return m === null ? "" : m.today && day === "auto" ? m.clock : `${m.day}, ${m.clock}`;
}

/** An exact moment inside a sentence ("opened ..."): `today at 18:00`, `12 Nov at 18:00`, `12 Nov 2025 at 18:00`. */
export function formatMomentSentence(t: T, iso: string, { now = Date.now(), lang = "en", zone }: MomentOptions = {}): string {
  const m = momentParts(iso, now, lang, zone);
  return m === null ? "" : m.today ? t("time.at.today", { clock: m.clock }) : t("time.at.day", { day: m.day, clock: m.clock });
}

/** A moment that is ahead (until, next run, ends): `Today 18:00`, `Tomorrow 09:00`, else `Fri 13 Nov, 09:00` (with the year when it is not this year). In a sentence (`until ...`): `18:00` for today, `tomorrow 09:00`. */
export function formatFuture(t: T, iso: string, { now = Date.now(), lang = "en", zone, sentence = false }: MomentOptions = {}): string {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "";
  const a = partsIn(at, zone, lang);
  const n = partsIn(new Date(now), zone, lang);
  const word = (key: string) => (sentence ? t(key).toLowerCase() : t(key));
  if (a.day === n.day) return sentence ? a.clock : `${t("time.today")} ${a.clock}`;
  if (a.day === addDays(n.day, 1)) return `${word("time.tomorrow")} ${a.clock}`;
  return `${dayLabel(at, zone, lang, a.year !== n.year, true)}, ${a.clock}`;
}

/* -- days (CL-708 3/4) ------------------------------------------------------------------------------------------------------------------------------------------------ */

const DAY = /^(\d{4})-(\d{2})-(\d{2})$/;

/** The calendar day of a value: a `YYYY-MM-DD` day as it is (no zone: a day is not a moment), or the day an instant falls on in a zone. null for a value that is neither. */
function ymdOf(value: string, zone: string | undefined, lang: Lang): { y: number; m: number; d: number } | null {
  const m = DAY.exec(value) ?? (Number.isNaN(new Date(value).getTime()) ? null : DAY.exec(partsIn(new Date(value), zone, lang).day));
  return m ? { y: Number(m[1]), m: Number(m[2]), d: Number(m[3]) } : null;
}

/** `YYYY-MM-DD` plus `n` calendar days (calendar arithmetic: no hour of a clock change is in it). */
export function addDays(day: string, n: number): string {
  const m = DAY.exec(day);
  return m ? new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]) + n)).toISOString().slice(0, 10) : day;
}

export interface DayOptions {
  now?: number;
  lang?: Lang;
  zone?: string; // for an instant: the zone whose day it is (default the reader's)
}

const thisYear = (now: number, zone: string | undefined, lang: Lang) => Number(partsIn(new Date(now), zone, lang).year);

/** A day: `12 Nov`, `12 Nov 2025` when it is not this year. The value is a `YYYY-MM-DD` day or an instant (its day in the zone). The value itself when it is neither. */
export function formatDay(value: string, { now = Date.now(), lang = "en", zone }: DayOptions = {}): string {
  const c = ymdOf(value, zone, lang);
  return c ? `${c.d} ${MONTHS[c.m - 1]}${c.y !== thisYear(now, zone, lang) ? ` ${c.y}` : ""}` : value;
}

/** A day heading: `Today`, `Yesterday`, else `Mon 10 Nov` (`Mon 10 Nov 2025` when it is not this year). Calendar days, never 24 hours. */
export function formatDayHeading(t: T, iso: string, { now = Date.now(), lang = "en", zone }: DayOptions = {}): string {
  const c = ymdOf(iso, zone, lang);
  if (!c) return "";
  const day = `${c.y}-${String(c.m).padStart(2, "0")}-${String(c.d).padStart(2, "0")}`;
  const today = partsIn(new Date(now), zone, lang).day;
  if (day === today) return t("time.today");
  if (day === addDays(today, -1)) return t("time.yesterday");
  const weekday = new Intl.DateTimeFormat(localeOf(lang), { timeZone: "UTC", weekday: "short" }).format(new Date(Date.UTC(c.y, c.m - 1, c.d)));
  return `${weekday} ${c.d} ${MONTHS[c.m - 1]}${c.y !== thisYear(now, zone, lang) ? ` ${c.y}` : ""}`;
}

/** The long day of a line that names today, as the greeting's eyebrow has it: `Friday 13 November`. */
export function formatDayLong(now: number = Date.now(), lang: Lang = "en"): string {
  const parts = new Intl.DateTimeFormat(localeOf(lang), { weekday: "long", day: "numeric", month: "long" }).formatToParts(new Date(now));
  const of = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
  return `${of("weekday")} ${of("day")} ${of("month")}`;
}

/** The day, long, for a hover: `Thursday 12 November 2026`. "" for a value that is not a day. */
export function formatLongDay(value: string, lang: Lang = "en", zone?: string): string {
  const c = ymdOf(value, zone, lang);
  if (!c) return "";
  const parts = new Intl.DateTimeFormat(localeOf(lang), { timeZone: "UTC", weekday: "long", day: "numeric", month: "long", year: "numeric" }).formatToParts(new Date(Date.UTC(c.y, c.m - 1, c.d)));
  const of = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
  return `${of("weekday")} ${of("day")} ${of("month")} ${of("year")}`;
}

/** A duration in minutes, from the same words as "how long ago" (`time.minutes`, `time.hours`, `time.days`): `41m`, `2h`, `2h 5m`, `2d`, `2d 3h`, the two largest units joined by a space. */
export function formatDuration(t: T, minutes: number): string {
  const m = Math.max(0, Math.floor(minutes));
  if (m < 60) return t("time.minutes", { n: m });
  if (m < 1440) return [t("time.hours", { n: Math.floor(m / 60) }), m % 60 ? t("time.minutes", { n: m % 60 }) : ""].filter(Boolean).join(" ");
  return [t("time.days", { n: Math.floor(m / 1440) }), Math.floor((m % 1440) / 60) ? t("time.hours", { n: Math.floor((m % 1440) / 60) }) : ""].filter(Boolean).join(" ");
}
