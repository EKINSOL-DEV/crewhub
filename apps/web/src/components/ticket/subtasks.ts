/* Subtasks (CL-111 S4): pure helpers. A subtask is a ticket whose key is its parent's key and a counter (`CL-111.2`). */
import { ApiError } from "../../api/client";
import type { Status, SubtaskCounts } from "../../api/types";

/* One open subtask in the detail of a 409 `subtasks_open` (CL-111 S2). `keys` is always there (S1); `subtasks` comes with S2. */
export interface SubtaskRef {
  key: string
  title: string
  status: Status
  assigneeId?: string | null
}
export interface SubtasksOpenDetail {
  keys?: string[]
  subtasks?: SubtaskRef[]
}


/** The parent's key of a subtask key (`CL-111.2` -> `CL-111`); null for a key that is not a subtask's. */
export function parentKeyOf(key: string): string | null {
  const m = /^(.+-\d+)\.\d+$/.exec(key);
  return m ? m[1] : null;
}

const counter = (key: string) => Number(key.slice(key.lastIndexOf(".") + 1));

/** Creation order: the counter of the key (the server lists most recently updated first). */
export const bySubNumber = <T extends { key: string }>(rows: readonly T[]): T[] => [...rows].sort((a, b) => counter(a.key) - counter(b.key));

/** Done counts rejected ones too (won't do): they are closed. */
export const closed = (status: Status) => status === "done";

export const percentOf = (c: SubtaskCounts) => (c.total === 0 ? 0 : Math.round((c.done / c.total) * 100));

export interface RefusedDone {
  /** The parent that could not become Done, when the open keys say so. */
  parentKey: string | null;
  /** The open subtasks: key, and title and status when the server said (S2 and later). */
  open: { key: string; title?: string; status?: Status; assigneeId?: string | null }[];
}

/* The 409 `subtasks_open` of a move or edit to Done. `keys` (S1) is enough; `subtasks` (S2) adds titles. Null for any other error. */
export function refusedDone(e: unknown): RefusedDone | null {
  if (!(e instanceof ApiError) || e.code !== "subtasks_open") return null;
  const d = (e.detail ?? {}) as SubtasksOpenDetail;
  const titled: SubtaskRef[] = Array.isArray(d.subtasks) ? d.subtasks : [];
  const keys = Array.isArray(d.keys) ? d.keys : titled.map((s) => s.key);
  const by = new Map(titled.map((s) => [s.key, s]));
  return { parentKey: keys.length ? parentKeyOf(keys[0]) : null, open: keys.map((key) => ({ key, title: by.get(key)?.title, status: by.get(key)?.status, assigneeId: by.get(key)?.assigneeId })) };
}
