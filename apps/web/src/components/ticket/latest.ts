/* The latest activity of one ticket, from the three sources the Activity block already reads: the newest progress line, the
   newest history row and the last comment. No endpoint of its own: progress and history come newest first with `limit=1`,
   and the last comment comes from `/api/activity/context` (the batched "last comment" read of the Waiting page, for people).
   Every key sits under the key of the tab it summarises, so a live event refreshes it with that tab. The reads (`useLatestActivity`, `latestKeys`) are in
   api/tickets.ts; this file is what they mean: the kinds and which one wins. */
import type { HistoryItem, LastComment, ProgressItem } from "../../api/types";

export type LatestActivity =
  | { kind: "progress"; at: string; item: ProgressItem }
  | { kind: "history"; at: string; item: HistoryItem }
  | { kind: "comment"; at: string; comment: LastComment };

/** Which existing Activity tab holds the item. */
export const tabOfLatest = (l: LatestActivity) => (l.kind === "progress" ? "progress" : l.kind === "history" ? "history" : "comments");

const time = (iso: string) => {
  const n = Date.parse(iso);
  return Number.isNaN(n) ? 0 : n;
};

/** The newest of up to three candidates; a tie goes to the comment, then the progress line (what a person reads first).
    `preferComment` (CL-290, a ticket that waits on someone): the newest comment wins when there is one, because it says what is asked; the wait itself
    is a history row that is newer than that comment and would hide it. */
export function pickLatest(progress: ProgressItem | undefined, history: HistoryItem | undefined, comment: LastComment | null | undefined, preferComment = false): LatestActivity | null {
  if (preferComment && comment) return { kind: "comment", at: comment.at, comment };
  const all: LatestActivity[] = [];
  if (comment) all.push({ kind: "comment", at: comment.at, comment });
  if (progress) all.push({ kind: "progress", at: progress.createdAt, item: progress });
  if (history) all.push({ kind: "history", at: history.ts, item: history });
  return all.reduce<LatestActivity | null>((best, c) => (best === null || time(c.at) > time(best.at) ? c : best), null);
}

