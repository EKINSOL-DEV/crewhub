import { describe, expect, it } from "vitest";
import { translate } from "../i18n";
import { addDays, formatAgo, formatDay, formatDayHeading, formatDuration, formatFuture, formatLong, formatLongDay, formatMoment, formatMomentSentence } from "./time";

const t = (key: string, vars?: Record<string, string | number>) => translate("en", key, vars);
const NOW = Date.UTC(2026, 5, 15, 12, 0, 0); // mid-year at noon UTC: a week back is the same month in every time zone
const ago = (ms: number) => new Date(NOW - ms).toISOString();
const MIN = 60_000, HOUR = 60 * MIN, DAY = 24 * HOUR;

describe("formatAgo (CL-708): the thresholds of the one rule", () => {
  it("a fresh time is a count until 7 days, then a date (the year only when it is not this year)", () => {
    expect(formatAgo(t, ago(30_000), { now: NOW })).toBe("now");
    expect(formatAgo(t, ago(5 * MIN), { now: NOW })).toBe("5m");
    expect(formatAgo(t, ago(3 * HOUR), { now: NOW })).toBe("3h");
    expect(formatAgo(t, ago(6 * DAY), { now: NOW })).toBe("6d");
    expect(formatAgo(t, ago(7 * DAY), { now: NOW })).toMatch(/^\d{1,2} Jun$/);
    expect(formatAgo(t, "2025-06-08T12:00:00.000Z", { now: NOW })).toMatch(/^\d{1,2} Jun 2025$/);
  });

  it("in a sentence it says ago, or on a date", () => {
    expect(formatAgo(t, ago(30_000), { now: NOW, sentence: true })).toBe("just now");
    expect(formatAgo(t, ago(5 * MIN), { now: NOW, sentence: true })).toBe("5m ago");
    expect(formatAgo(t, ago(6 * DAY), { now: NOW, sentence: true })).toBe("6d ago");
    expect(formatAgo(t, ago(7 * DAY), { now: NOW, sentence: true })).toMatch(/^on \d{1,2} Jun$/);
  });

  it("a wait or an age is always a count, never a date", () => {
    expect(formatAgo(t, ago(6 * DAY), { now: NOW, kind: "age" })).toBe("6d");
    expect(formatAgo(t, ago(45 * DAY), { now: NOW, kind: "age" })).toBe("45d");
    expect(formatAgo(t, ago(400 * DAY), { now: NOW, kind: "age", sentence: true })).toBe("400d ago");
  });

  it("a moment ahead of the clock reads as now, and a bad time as nothing", () => {
    expect(formatAgo(t, new Date(NOW + DAY).toISOString(), { now: NOW })).toBe("now");
    expect(formatAgo(t, "not a time", { now: NOW })).toBe("");
  });
});

describe("formatLong", () => {
  it("is the exact moment with the weekday, the year and the zone", () => {
    expect(formatLong("2026-11-12T18:04:00.000Z")).toMatch(/^[A-Z][a-z]{2} \d{1,2} [A-Z][a-z]{2} 2026, \d{2}:\d{2} \(.+\)$/);
    expect(formatLong("nope")).toBe("");
  });
});

describe("formatMoment and formatFuture (CL-708): exact and future moments", () => {
  // the zone is given, so the answers do not depend on the machine's own zone
  const at = (iso: string) => `${iso}:00.000Z`;
  const z = { now: NOW, zone: "UTC" };

  it("an exact moment is the clock alone for today, else the day and the clock, with the year when it is not this year", () => {
    expect(formatMoment(at("2026-06-15T09:30"), z)).toBe("09:30");
    expect(formatMoment(at("2026-06-14T09:30"), z)).toBe("14 Jun, 09:30");
    expect(formatMoment(at("2025-06-14T09:30"), z)).toBe("14 Jun 2025, 09:30");
    expect(formatMoment(at("2026-06-15T09:30"), { ...z, day: "always" })).toBe("15 Jun, 09:30"); // the owner approval dialog: the day even for today
    expect(formatMoment("nope", z)).toBe("");
  });

  it("a future moment says Today or Tomorrow, then the weekday and the day; in a sentence today is the clock alone", () => {
    expect(formatFuture(t, at("2026-06-15T18:00"), z)).toBe("Today 18:00");
    expect(formatFuture(t, at("2026-06-16T09:00"), z)).toBe("Tomorrow 09:00");
    expect(formatFuture(t, at("2026-06-19T09:00"), z)).toBe("Fri 19 Jun, 09:00");
    expect(formatFuture(t, at("2027-01-04T09:00"), z)).toBe("Mon 4 Jan 2027, 09:00");
    expect(formatFuture(t, at("2026-06-15T18:00"), { ...z, sentence: true })).toBe("18:00");
    expect(formatFuture(t, at("2026-06-16T09:00"), { ...z, sentence: true })).toBe("tomorrow 09:00");
  });

  it("a zone is the zone's day and clock (a schedule is in the install's zone)", () => {
    expect(formatFuture(t, at("2026-06-15T23:30"), { now: NOW, zone: "Asia/Tokyo" })).toBe("Tomorrow 08:30");
  });
});

describe("days (CL-708): formatDay, formatDayHeading, addDays", () => {
  const z = { now: NOW, zone: "UTC" };

  it("a day is `12 Nov`, with the year when it is not this year, and September is Sep", () => {
    expect(formatDay("2026-11-12", z)).toBe("12 Nov");
    expect(formatDay("2025-09-26", z)).toBe("26 Sep 2025");
    expect(formatDay("2026-06-14T23:30:00.000Z", z)).toBe("14 Jun");
    expect(formatDay("2026-06-14T23:30:00.000Z", { now: NOW, zone: "Asia/Tokyo" })).toBe("15 Jun"); // the zone's day
    expect(formatLongDay("2026-11-12")).toBe("Thursday 12 November 2026");
  });

  it("a heading is Today, Yesterday (calendar days, across a month end), else the weekday and the day", () => {
    expect(formatDayHeading(t, "2026-06-15T09:00:00.000Z", z)).toBe("Today");
    expect(formatDayHeading(t, "2026-06-14T09:00:00.000Z", z)).toBe("Yesterday");
    expect(formatDayHeading(t, "2026-06-30T20:00:00.000Z", { now: Date.UTC(2026, 6, 1, 12), zone: "UTC" })).toBe("Yesterday");
    expect(formatDayHeading(t, "2026-06-10T09:00:00.000Z", z)).toBe("Wed 10 Jun");
    expect(formatDayHeading(t, "2025-12-31T09:00:00.000Z", z)).toBe("Wed 31 Dec 2025");
  });

  it("addDays is calendar arithmetic", () => {
    expect(addDays("2026-03-01", -1)).toBe("2026-02-28");
    expect(addDays("2026-12-31", 1)).toBe("2027-01-01");
  });
});

describe("duration, a moment in a sentence, tomorrow across a clock change (CL-708 4/4)", () => {
  it("a duration is Nm, Nh, Nh Nm, Nd, Nd Nh", () => {
    expect([41, 60, 90, 125, 1440, 2880, 3000].map((m) => formatDuration(t, m))).toEqual(["41m", "1h", "1h 30m", "2h 5m", "1d", "2d", "2d 2h"]);
  });

  it("an exact moment inside a sentence says today at, or the day at", () => {
    const z = { now: NOW, zone: "UTC" };
    expect(formatMomentSentence(t, "2026-06-15T09:30:00.000Z", z)).toBe("today at 09:30");
    expect(formatMomentSentence(t, "2026-06-14T09:30:00.000Z", z)).toBe("14 Jun at 09:30");
    expect(formatMomentSentence(t, "2025-06-14T09:30:00.000Z", z)).toBe("14 Jun 2025 at 09:30");
  });

  it("tomorrow is the next calendar day, also on the day the clocks go back (25 hours)", () => {
    // 00:30 on 25 Oct 2026 in Brussels: now + 24 h is still the 25th, but tomorrow is the 26th
    expect(formatFuture(t, "2026-10-26T07:00:00.000Z", { now: Date.UTC(2026, 9, 24, 22, 30), zone: "Europe/Brussels" })).toBe("Tomorrow 08:00");
  });
});
