/* CL-524 step 2: what a person has read of a ticket's comments. The server keeps one mark per person per ticket (the `seq` of the newest comment seen). The page
   keeps the mark it OPENED with (so the line "Already read" stays while the comments are read), folds the threads by it, and moves the mark forward once the
   newest thread has been in view. With no mark (a first visit, an agent) the fold is step 1's: the newest FOLD_THREADS threads. */
import { useEffect, useRef, useState, type RefObject } from "react";
import type { CommentOut } from "../../api/types";
import { usePostRead } from "../../api/tickets";

export const FOLD_THREADS = 5;
/* With a mark: every unread thread, and at most this many already-read ones, stay on the page. */
export const READ_KEPT = 2;

/** The mark as the page found it, kept until another ticket opens (the first answer for this ticket). */
export function useOpenedMark(ticketRef: string, serverMark: number | null, ready: boolean): number | null {
  const [opened, setOpened] = useState<{ ref: string; mark: number | null } | null>(null);
  if (ready && opened?.ref !== ticketRef) setOpened({ ref: ticketRef, mark: serverMark }); /* set while rendering: React runs this component again at once */
  return opened?.ref === ticketRef ? opened.mark : serverMark;
}

export interface Fold {
  /** Root ids, in the order they came (newest activity first). */
  rootIds: string[];
  /** The threads that stay on the page while the older ones are folded. */
  shown: Set<string>;
  /** The root id of the first thread already read, when there are new threads above it: the line "Already read" goes above it, the new threads are above the line. */
  markerBefore: string | null;
}

export function foldThreads(all: CommentOut[], mark: number | null): Fold {
  const rootIds = [...new Set(all.map((c) => c.rootId))];
  if (mark === null) return { rootIds, shown: new Set(rootIds.slice(0, FOLD_THREADS)), markerBefore: null };
  const latest = new Map<string, number>();
  for (const c of all) latest.set(c.rootId, Math.max(latest.get(c.rootId) ?? 0, c.seq ?? 0));
  const unread = rootIds.filter((id) => (latest.get(id) ?? 0) > mark);
  const read = rootIds.filter((id) => (latest.get(id) ?? 0) <= mark);
  return {
    rootIds,
    shown: new Set([...unread, ...read.slice(0, READ_KEPT)]),
    markerBefore: unread.length > 0 ? (read[0] ?? null) : null,
  };
}

/** Posts the mark once per newest comment, when the first (newest) thread has come into view. */
export function useMarkRead(ticketRef: string, panel: RefObject<HTMLElement | null>, enabled: boolean, newestSeq: number, serverMark: number | null, firstRoot: string | undefined) {
  const post = usePostRead(ticketRef);
  const sent = useRef({ ref: "", seq: 0 });
  const { mutate } = post;
  useEffect(() => {
    if (sent.current.ref !== ticketRef) sent.current = { ref: ticketRef, seq: 0 };
    if (!enabled || newestSeq <= 0 || newestSeq <= Math.max(sent.current.seq, serverMark ?? 0)) return;
    const first = panel.current?.querySelector(".thread > li");
    if (!first || typeof IntersectionObserver === "undefined") return;
    const seen = new IntersectionObserver((entries) => {
      if (!entries.some((e) => e.isIntersecting) || document.visibilityState !== "visible" || newestSeq <= sent.current.seq) return;
      sent.current = { ref: ticketRef, seq: newestSeq };
      mutate(newestSeq);
    });
    seen.observe(first);
    return () => seen.disconnect();
  }, [ticketRef, panel, enabled, newestSeq, serverMark, firstRoot, mutate]);
}
