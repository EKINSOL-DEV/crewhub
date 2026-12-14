/* Collapsed board columns (CL-129): which columns a person has folded to a strip. Remembered per person and per project, in this
   browser only (localStorage), with the phone (under 560 px) and the desktop kept apart: folding Done on a laptop must not hide it on
   a phone. Nothing is collapsed until the person does it. */
import { useCallback, useEffect, useState, useSyncExternalStore } from "react";
import { STATUSES } from "../../api/types";
import { READY, type ColumnId } from "./board-ops";

/* Every column id in board order: the five statuses with the ready-for-deploy column after In progress (CL-128). */
export const COLUMN_IDS: readonly ColumnId[] = ["backlog", "planned", "in_progress", READY, "review", "done"];

export const PHONE_QUERY = "(max-width: 559px)";
/** How long a dragged card rests over a strip before it springs open. */
export const SPRING_MS = 500;

export const columnPrefsKey = (userId: string, slug: string, phone: boolean) => `crewhub.board-columns.${userId}.${slug}${phone ? ".phone" : ""}`;

/** The saved list, or none: anything that is not a list of statuses is ignored, unknown and repeated names are dropped, board order is kept. */
export function readCollapsed(key: string): ColumnId[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(key) ?? "null");
    const list = (saved as { collapsed?: unknown } | null)?.collapsed;
    if (!Array.isArray(list)) return [];
    return COLUMN_IDS.filter((s) => list.includes(s));
  } catch {
    return [];
  }
}

export function writeCollapsed(key: string, collapsed: readonly ColumnId[]) {
  try {
    if (collapsed.length === 0) localStorage.removeItem(key);
    else localStorage.setItem(key, JSON.stringify({ collapsed }));
  } catch {
    /* storage refused (private window, quota): the folds last until the page is left */
  }
}

export const collapse = (list: readonly ColumnId[], status: ColumnId): ColumnId[] => COLUMN_IDS.filter((s) => s === status || list.includes(s));
export const expand = (list: readonly ColumnId[], status: ColumnId): ColumnId[] => list.filter((s) => s !== status);
/* `order`: the columns on the board now (the ready-for-deploy column exists only with the deploy feature on). */
export const collapseOthers = (status: ColumnId, order: readonly ColumnId[] = STATUSES): ColumnId[] => order.filter((s) => s !== status);

const subscribePhone = (cb: () => void) => {
  if (typeof matchMedia !== "function") return () => undefined;
  const mq = matchMedia(PHONE_QUERY);
  mq.addEventListener("change", cb);
  return () => mq.removeEventListener("change", cb);
};
const isPhone = () => typeof matchMedia === "function" && matchMedia(PHONE_QUERY).matches;

export interface ColumnFolds {
  collapsed: ReadonlySet<ColumnId>;
  fold: (status: ColumnId) => void;
  unfold: (status: ColumnId) => void;
  foldOthers: (status: ColumnId, order?: readonly ColumnId[]) => void;
  unfoldAll: () => void;
}

export function useColumnFolds(userId: string | undefined, slug: string): ColumnFolds {
  const phone = useSyncExternalStore(subscribePhone, isPhone, () => false);
  const key = columnPrefsKey(userId ?? "", slug, phone);
  const [state, setState] = useState(() => ({ key, list: readCollapsed(key) }));
  /* A new person, project or width class reads its own saved list. */
  useEffect(() => {
    setState((cur) => (cur.key === key ? cur : { key, list: readCollapsed(key) })); // eslint-disable-line react-hooks/set-state-in-effect -- re-reads storage when the key changes
  }, [key]);
  const list = state.key === key ? state.list : readCollapsed(key);
  const set = useCallback((next: ColumnId[]) => {
    writeCollapsed(key, next);
    setState({ key, list: next });
  }, [key]);
  return {
    collapsed: new Set(list),
    fold: useCallback((s) => set(collapse(list, s)), [list, set]),
    unfold: useCallback((s) => set(expand(list, s)), [list, set]),
    foldOthers: useCallback((s, order) => set(collapseOthers(s, order)), [set]),
    unfoldAll: useCallback(() => set([]), [set]),
  };
}
