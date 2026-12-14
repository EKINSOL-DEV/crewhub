/* The burn-up's geometry (CL-37 M4b): pure functions from the server's days to what the chart draws. The plot is an SVG with
   viewBox 0 0 100 100 stretched to its box (kit.css `.chart-plot`): x runs 0..100 over the days, y is 100 at zero and 0 at
   the top of the scale. Lines go point to point: a curve is never smoothed and never forced to rise (a reopened ticket or
   a detach shows as a dip). */
import type { BurnupDay, BurnupMarker } from "../../api/types";

export type Series = "scope" | "started" | "completed";
export const SERIES: readonly Series[] = ["scope", "started", "completed"];
/** The hidden table shows the last two weeks. */
export const TABLE_DAYS = 14;

const round = (n: number) => Math.round(n * 100) / 100;
const count = (n: number) => (Number.isFinite(n) && n > 0 ? n : 0);

/** The largest number in the window, over the three series. */
export function burnupMax(days: readonly BurnupDay[]): number {
  return days.reduce((max, d) => Math.max(max, count(d.scope), count(d.started), count(d.completed)), 0);
}

/** The top of the y axis: a tenth above the largest number, so the scope line never lies on the edge; 1 for an empty window. */
export const burnupTop = (max: number): number => (max > 0 ? max * 1.1 : 1);

/** The grid lines: at most four round numbers (1, 2, 5, 10, 20, 50, …) below the top. */
export function burnupTicks(max: number): number[] {
  if (max <= 0) return [];
  /* the smallest step of each family (1, 10, …; 2, 20, …; 5, 50, …) that fits, then the smallest of the three */
  const step = Math.min(
    ...[1, 2, 5].map((mult) => {
      let s = mult;
      while (max / s > 4) s *= 10;
      return s;
    }),
  );
  const ticks: number[] = [];
  for (let v = step; v <= max; v += step) ticks.push(v);
  return ticks;
}

/** x of day `index` of `total`, 0..100. One day alone has no width: it sits at the right edge, where today is. */
export const dayX = (index: number, total: number): number => (total <= 1 ? 100 : round((index / (total - 1)) * 100));

/** y of a number on a scale that ends at `top`: 100 at zero, 0 at the top, never outside the plot. */
export function valueY(value: number, top: number): number {
  if (!(top > 0)) return 100;
  return round(100 - Math.min(1, count(value) / top) * 100);
}

/** The `d` of a line through one number per day. No days: no line. One day: a level line over the whole width. */
export function burnupPath(values: readonly number[], top: number): string {
  if (values.length === 0) return "";
  if (values.length === 1) return `M0 ${valueY(values[0], top)}H100`;
  return values.map((v, i) => `${i === 0 ? "M" : "L"}${dayX(i, values.length)} ${valueY(v, top)}`).join("");
}

/** The `d` of the area under a line, closed on the base line. */
export function burnupArea(values: readonly number[], top: number): string {
  const line = burnupPath(values, top);
  return line === "" ? "" : `${line}V100H0Z`;
}

export interface PlacedMarker {
  day: string;
  kind: BurnupMarker["kind"];
  x: number;
}

/** The markers that fall on a day of the window, each once, with its x. */
export function placeMarkers(days: readonly BurnupDay[], markers: readonly BurnupMarker[]): PlacedMarker[] {
  const index = new Map(days.map((d, i) => [d.day, i]));
  const seen = new Set<string>();
  const out: PlacedMarker[] = [];
  for (const m of markers) {
    const at = index.get(m.day);
    const id = `${m.kind} ${m.day}`;
    if (at === undefined || seen.has(id)) continue;
    seen.add(id);
    out.push({ day: m.day, kind: m.kind, x: dayX(at, days.length) });
  }
  return out;
}

/** Whether there is anything to draw: a window in which no day has a ticket is not a chart. */
export const hasPlot = (days: readonly BurnupDay[]): boolean => burnupMax(days) > 0;

/** The rows of the hidden table: the last `TABLE_DAYS` days, oldest first. */
export const tableDays = (days: readonly BurnupDay[]): BurnupDay[] => days.slice(-TABLE_DAYS);
