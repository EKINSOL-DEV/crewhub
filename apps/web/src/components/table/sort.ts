/* Sorting a table by its column headers (CL-275). The state lives in the URL, like the filters: `?sort=<column>&dir=asc|desc`, so a reload and a shared
   link keep it. No `sort` = the table's own order, untouched. A first click on a column sorts it ascending, a second turns the order. Only for tables
   that hold ALL their rows in the browser: a table that pages from the server (a cursor, "Load more") must be sorted by the server, never by the
   loaded page alone. */
import { useCallback, useMemo } from "react";
import { useSearchParams } from "react-router-dom";

export type SortDir = "asc" | "desc";
export interface SortState<C extends string = string> {
  col: C;
  dir: SortDir;
}

/** The sort of the URL, when it names one of `columns`; anything else is no sort (the table's own order). */
export function parseSort<C extends string>(params: URLSearchParams, columns: readonly C[]): SortState<C> | null {
  const col = params.get("sort");
  const dir = params.get("dir");
  if (!col || !(columns as readonly string[]).includes(col)) return null;
  return { col: col as C, dir: dir === "desc" ? "desc" : "asc" };
}

export function useTableSort<C extends string>(columns: readonly C[]) {
  const [params, setParams] = useSearchParams();
  const sort = useMemo(() => parseSort(params, columns), [params, columns]);
  const toggle = useCallback(
    (col: C) =>
      setParams(
        (cur) => {
          const now = parseSort(cur, columns);
          const next = new URLSearchParams(cur);
          next.set("sort", col);
          next.set("dir", now?.col === col && now.dir === "asc" ? "desc" : "asc");
          return next;
        },
        { replace: true },
      ),
    [setParams, columns],
  );
  return { sort, toggle };
}

/** The sort as an API query part (`sort=title&dir=asc`, no leading "&"), for a table the SERVER sorts (a cursor-paged one); "" without a sort. */
export const sortQuery = (sort: SortState | null): string => (sort ? `sort=${encodeURIComponent(sort.col)}&dir=${sort.dir}` : "");

export type Compare<T> = (a: T, b: T) => number;

/** The rows in the order of `sort` (a copy); no sort = the very same order. Equal rows keep their own order, in both directions. */
export function sortRows<T, C extends string>(rows: readonly T[], sort: SortState<C> | null, compare: Record<C, Compare<T>>): T[] {
  if (!sort) return [...rows];
  const by = compare[sort.col];
  const sign = sort.dir === "asc" ? 1 : -1;
  return [...rows].sort((a, b) => sign * by(a, b));
}

const collator = new Intl.Collator(undefined, { sensitivity: "base", numeric: true });
/** Text, case and accents aside; a missing text sorts last in ascending order. */
export const byText = <T,>(of: (row: T) => string | null | undefined): Compare<T> => (a, b) => {
  const x = of(a) ?? "";
  const y = of(b) ?? "";
  if (!x || !y) return x === y ? 0 : x ? -1 : 1;
  return collator.compare(x, y);
};
/** A number, or a time as its milliseconds: the VALUE, never the text shown for it ("8d"). A missing one sorts last. */
export const byNumber = <T,>(of: (row: T) => number | null | undefined): Compare<T> => (a, b) => {
  const x = of(a);
  const y = of(b);
  if (x == null || y == null) return x == null && y == null ? 0 : x == null ? 1 : -1;
  return x - y;
};
export const byTime = <T,>(of: (row: T) => string | null | undefined): Compare<T> => byNumber((row) => {
  const at = of(row);
  const ms = at ? Date.parse(at) : NaN;
  return Number.isNaN(ms) ? null : ms;
});
/** A ticket key "CL-10": the project letters, then the NUMBER as a number (CL-9 before CL-10). */
export const byTicketKey = <T,>(of: (row: T) => string): Compare<T> => (a, b) => {
  const [pa, na] = splitKey(of(a));
  const [pb, nb] = splitKey(of(b));
  return pa === pb ? na - nb : collator.compare(pa, pb);
};
function splitKey(key: string): [string, number] {
  const at = key.lastIndexOf("-");
  const n = at < 0 ? NaN : Number(key.slice(at + 1));
  return at < 0 || Number.isNaN(n) ? [key, 0] : [key.slice(0, at), n];
}
