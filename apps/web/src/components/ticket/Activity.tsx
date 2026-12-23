/* Activity block: Comments, Progress and History tabs, and the composer under the comments. */
import { useEffect, useRef, useState, type ComponentProps, type KeyboardEvent } from "react";
import type { Ticket } from "../../api/types";
import { Button } from "../primitives";
import { TicketFollowups } from "../../intake/TicketFollowups";
import { useT } from "../../i18n";
import { useToast } from "../Toast";
import { COMMENT_ID } from "./commentHash";
import { CommentThread } from "./Comments";
import { Composer } from "./Composer";
import { HistoryTab } from "./History";
import { useComments } from "../../api/tickets";
import { ProgressTab } from "./Progress";
import { foldThreads, useMarkRead, useOpenedMark } from "./readMark";

export type ActivityTab = "comments" | "progress" | "history";
type Tab = ActivityTab;
/* A deep link may need older comments: stop paging after this many extra pages and say so. */
const MAX_DEEP_LINK_PAGES = 20;

interface ActivityProps {
  ticketRef: string;
  ticket: Ticket;
  tab: Tab;
  onTab: (tab: Tab) => void;
  /** Comment id from `#c-<id>`, and the location key so the same link followed again re-runs the jump. */
  focusComment?: string | null;
  focusKey?: string;
  /** The page's comment draft, handed to the top-level composer. */
  draft?: ComponentProps<typeof Composer>["draft"];
  /** A handle the page can ask to put the caret in the top-level composer (the `r` key). */
  composerRef?: ComponentProps<typeof Composer>["editorRef"];
}

export function Activity({ ticketRef, ticket, tab, onTab, focusComment = null, focusKey = "", draft, composerRef }: ActivityProps) {
  const { t } = useT();
  const { toast } = useToast();
  const [highlightId, setHighlightId] = useState<string | null>(null);
  const jump = useRef({ key: "", pages: 0, done: false });
  const comments = useComments(ticketRef);
  const all = comments.data?.pages.flatMap((p) => p.comments) ?? [];
  const [showOlder, setShowOlder] = useState(false);
  useEffect(() => setShowOlder(false), [ticketRef]);
  /* CL-524: the threads come newest first; the fold keeps the newest ones (step 2: the unread ones and two read ones, by the mark the page opened with). */
  const pages = comments.data?.pages ?? [];
  const mark = useOpenedMark(ticketRef, pages[0]?.readUpTo ?? null, comments.isSuccess);
  const { rootIds, shown, markerBefore } = foldThreads(all, mark);
  const visible = showOlder ? all : all.filter((c) => shown.has(c.rootId));
  const olderThreads = rootIds.length - shown.size;
  const olderMore = pages.length > 0 ? pages[pages.length - 1]!.remainingThreads : 0;
  const panel = useRef<HTMLDivElement>(null);
  const newestSeq = all.reduce((n, c) => Math.max(n, c.seq ?? 0), 0);
  useMarkRead(ticketRef, panel, tab === "comments" && comments.isSuccess, newestSeq, pages[0]?.readUpTo ?? null, rootIds[0]);
  const { fetchNextPage, hasNextPage, isFetchingNextPage, isSuccess } = comments;
  const found = !!focusComment && all.some((c) => c.id === focusComment);

  /* Deep link: load pages until the comment is there, scroll it into view and flash it; give up with a toast. */
  useEffect(() => {
    if (!focusComment || tab !== "comments" || !isSuccess) return;
    if (jump.current.key !== focusKey) jump.current = { key: focusKey, pages: 0, done: false };
    if (jump.current.done) return;
    if (!COMMENT_ID.test(focusComment)) {
      jump.current.done = true;
      toast(t("ticket.comment.notFound"), t("ticket.comment.notFoundText"));
    } else if (found) {
      /* A comment in the folded part: unfold first, the effect runs again once it is on the page. */
      const root = all.find((c) => c.id === focusComment)?.rootId;
      if (!showOlder && root && !shown.has(root)) {
        setShowOlder(true);
        return;
      }
      jump.current.done = true;
      const el = document.getElementById(`c-${focusComment}`);
      const target = el?.querySelector(".comment-head") ?? el;
      target?.scrollIntoView({ block: "center" });
      /* Cards above (the grill, the subtasks) can still grow after the jump: look once more and follow if the comment left the screen. */
      setTimeout(() => {
        const r = target?.getBoundingClientRect();
        if (r && (r.bottom < 0 || r.top > window.innerHeight)) target?.scrollIntoView({ block: "center" });
      }, 700);
      setHighlightId(focusComment);
    } else if (hasNextPage && jump.current.pages < MAX_DEEP_LINK_PAGES) {
      if (!isFetchingNextPage) {
        jump.current.pages += 1;
        void fetchNextPage();
      }
    } else if (!isFetchingNextPage) {
      jump.current.done = true;
      toast(t("ticket.comment.notFound"), t("ticket.comment.notFoundText"));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `all` and `shown` follow `found` and `showOlder`
  }, [focusComment, focusKey, tab, isSuccess, found, showOlder, hasNextPage, isFetchingNextPage, fetchNextPage, toast, t]);
  useEffect(() => {
    if (!highlightId) return;
    const id = setTimeout(() => setHighlightId(null), 2600);
    return () => clearTimeout(id);
  }, [highlightId]);

  const tabs: Tab[] = ["comments", "progress", "history"];
  /* In-page tabs (state, not a URL): a tablist of button.tab with roving focus; Left/Right wrap, Home/End jump. */
  const onTabKeys = (e: KeyboardEvent<HTMLDivElement>) => {
    const at = tabs.indexOf(tab);
    const to = e.key === "ArrowRight" ? at + 1 : e.key === "ArrowLeft" ? at - 1 : e.key === "Home" ? 0 : e.key === "End" ? tabs.length - 1 : null;
    if (to === null) return;
    e.preventDefault();
    const next = tabs[(to + tabs.length) % tabs.length];
    onTab(next);
    document.getElementById(`tab-${next}`)?.focus();
  };
  const tabLabel: Record<Tab, string> = { comments: t("ticket.activity.comments"), progress: t("ticket.activity.progress"), history: t("ticket.activity.history") };
  return (
    <section className="block" aria-labelledby="activity-title" id="activity">
      <div className="block-head">
        <h2 className="block-title" id="activity-title">{t("ticket.activity.title")}</h2>
        {/* A tab is the kit's `.tab` pattern (role=tab in a tablist), not one of the five primitives. */}
        <div className="tabs" role="tablist" aria-label={t("ticket.activity.filter")} style={{ border: 0 }} onKeyDown={onTabKeys}>
          {tabs.map((k) => (
            <button
              key={k}
              id={`tab-${k}`}
              className="tab"
              role="tab"
              type="button"
              aria-selected={tab === k}
              tabIndex={tab === k ? 0 : -1}
              aria-controls={`panel-${k}`}
              onClick={() => onTab(k)}
            >
              {tabLabel[k]}
            </button>
          ))}
        </div>
      </div>

      {tab === "comments" ? (
        <div role="tabpanel" id="panel-comments" aria-labelledby="tab-comments" ref={panel}>
          <Composer ticketRef={ticketRef} ticket={ticket} draft={draft} editorRef={composerRef} />
          {!ticket.parentKey && <TicketFollowups slug={ticket.project.slug} ticketId={ticket.id} />}
          {comments.isPending ? <p className="muted" role="status">{t("common.loading")}</p> : null}
          {comments.isError ? <p role="alert">{t("ticket.activity.loadFailed")}</p> : null}
          {comments.isSuccess && all.length === 0 ? <p className="muted">{t("ticket.activity.empty")}</p> : null}
          {visible.length > 0 ? <CommentThread comments={visible} ticketRef={ticketRef} ticket={ticket} highlightId={highlightId} markerBefore={markerBefore} /> : null}
          {!showOlder && olderThreads > 0 ? (
            <Button size="sm" className="section-gap" onClick={() => setShowOlder(true)}>
              {t(olderMore > 0 ? "ticket.activity.olderMore" : "ticket.activity.older", { count: olderThreads + olderMore })}
            </Button>
          ) : null}
          {showOlder && comments.hasNextPage ? (
            <Button size="sm" className="section-gap" disabled={comments.isFetchingNextPage} onClick={() => void comments.fetchNextPage()}>
              {t("ticket.activity.more")}
            </Button>
          ) : null}
        </div>
      ) : tab === "progress" ? (
        <div role="tabpanel" id="panel-progress" aria-labelledby="tab-progress">
          <ProgressTab ticketRef={ticketRef} ticketKey={ticket.key} />
        </div>
      ) : (
        <div role="tabpanel" id="panel-history" aria-labelledby="tab-history">
          <HistoryTab ticketRef={ticketRef} />
        </div>
      )}
    </section>
  );
}
