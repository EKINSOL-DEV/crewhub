/* The latest activity in the ticket page's side panel, with "Show all activity" (jumps to the Activity block, on the tab that
   holds the item) and "Newest comment" (jumps to the top of the thread, where the newest comment is). A Card with a body and Buttons: no new component.
   CL-290: `dock` is the phone's variant (`latest-dock`): ONE line fixed right above the bottom bar, the item cut to the line and two small Buttons; it is
   hidden while a text field has focus, so the keyboard, the field and the bar's buttons are never covered. On a ticket that waits on someone the item is
   the newest comment (what is asked), not the wait event; the desktop card keeps the newest event (the owner, CL-290 Q4). */
import { useEffect, useRef, useState } from "react";
import { useT } from "../../i18n";
import type { Ticket } from "../../api/types";
import { Avatar } from "../Avatar";
import { Icon } from "../Icon";
import { Button, Card } from "../primitives";
import { useComments } from "../../api/tickets";
import { LatestItem } from "./LatestItem";
import { RichView } from "./Rich";
import { tabOfLatest, type LatestActivity } from "./latest";
import { useLatestActivity } from "../../api/tickets";
import type { ActivityTab } from "./Activity";
import { Time } from "../Time";

const isField = (el: Element | null) => !!el && (el.matches("input, textarea, select, [contenteditable]:not([contenteditable=false])"));

/** true while a text field (an input, a textarea or the rich editor) has focus. */
function useFieldFocus(on: boolean): boolean {
  const [typing, setTyping] = useState(false);
  useEffect(() => {
    if (!on) return;
    const update = () => setTyping(isField(document.activeElement));
    const later = () => setTimeout(update, 0); // activeElement is the body for a moment between two fields
    update();
    document.addEventListener("focusin", update);
    document.addEventListener("focusout", later);
    return () => {
      document.removeEventListener("focusin", update);
      document.removeEventListener("focusout", later);
    };
  }, [on]);
  return typing;
}

type StripProps = { ticketRef: string; ticket: Ticket; onShowAll: (tab: ActivityTab) => void; onJumpNewest: () => void };

export function LatestStrip({ dock = false, ...p }: StripProps & { dock?: boolean }) {
  return dock ? <LatestDock {...p} /> : <LatestCard {...p} />;
}

/* The whole text of the newest comment, for the grown strip: the comments are the thread's own query (a cache hit); the newest threads come first (CL-524), so
   the first page holds it. The comment is the one the strip names (same time), else the newest one that is not a system line. */
function useFullComment(ref: string, at: string | null, on: boolean) {
  const comments = useComments(ref);
  if (!on) return null;
  const all = (comments.data?.pages ?? []).flatMap((pg) => pg.comments).filter((c) => !c.deletedAt && !(c.body && "system" in c.body));
  return all.find((c) => c.createdAt === at) ?? all.reduce<(typeof all)[number] | null>((n, c) => (!n || c.createdAt > n.createdAt ? c : n), null);
}

/* CL-290: the phone's strip. The text is a disclosure Button (aria-expanded): a comment grows to its whole text (wrapped, at most 40% of the screen
   and scrolling inside), a second tap, a tap outside, Escape, a field getting focus or another ticket closes it. An event line has nothing more to show. */
function LatestDock({ ticketRef, ticket, onShowAll, onJumpNewest }: StripProps) {
  const { t } = useT();
  const waiting = !!ticket.waitingOn && ticket.status !== "done" && !ticket.archivedAt;
  const { latest, pending, failed } = useLatestActivity(ticketRef, ticket.id, ticket.commentCount, true, 0, waiting);
  const typing = useFieldFocus(true);
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLElement>(null);
  const comment = latest?.kind === "comment" ? latest.comment : null;
  const grown = open && comment !== null && !typing;
  const full = useFullComment(ticketRef, comment?.at ?? null, grown);
  useEffect(() => setOpen(false), [ticketRef, typing]);
  useEffect(() => {
    if (!grown) return;
    const outside = (e: Event) => { if (box.current && !box.current.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", esc);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", esc);
    };
  }, [grown]);
  const go = (l: LatestActivity | null) => { setOpen(false); onShowAll(l ? tabOfLatest(l) : "comments"); };
  return (
    <Card as="section" ref={box} bleed className="latest-strip latest-dock" aria-label={t("ticket.latest.title")} data-testid="latest-dock" data-open={grown || undefined} hidden={typing}>
      <Card.Body compact>
        {grown ? (
          <div className="latest-dock-full" id="latest-dock-full" data-testid="latest-dock-full" tabIndex={0} aria-label={t("ticket.latest.full", { name: comment.author.displayName })}>
            {full && full.body && !("system" in full.body) ? <RichView body={full.body} className="comment-body prose prose-sm" /> : <p>{full ? full.bodyMarkdown ?? comment.excerpt ?? "" : comment.excerpt ?? ""}</p>}
            <Time iso={comment.at} kind="moment" />
          </div>
        ) : null}
        <div className="latest-row">
          {pending ? <p className="muted" role="status">{t("common.loading")}</p> : null}
          {!pending && failed ? <p role="alert">{t("ticket.latest.loadFailed")}</p> : null}
          {!pending && !failed && !latest ? <p className="muted">{t("ticket.latest.none")}</p> : null}
          {comment ? (
            <Button variant="ghost" size="sm" className="latest-dock-toggle" expanded={grown} aria-controls="latest-dock-full" aria-label={t(grown ? "ticket.latest.close" : "ticket.latest.open", { name: comment.author.displayName })} onClick={() => setOpen(!open)}>
              <Avatar kind={comment.author.kind} name={comment.author.displayName} size="xs" />
              <strong>{comment.author.displayName}</strong>
              <span>{comment.excerpt ?? ""}</span>
            </Button>
          ) : latest ? <LatestItem latest={latest} ticketKey={ticket.key} short /> : null}
        </div>
        <Button size="sm" aria-label={t("ticket.latest.showAll")} onClick={() => go(latest)}>{t("ticket.latest.allShort")}</Button>
        {ticket.commentCount > 0 ? <Button size="sm" variant="ghost" aria-label={t("ticket.latest.newest")} onClick={() => { setOpen(false); onJumpNewest(); }}>{t("ticket.latest.newestShort")}</Button> : null}
      </Card.Body>
    </Card>
  );
}

function LatestCard({ ticketRef, ticket, onShowAll, onJumpNewest }: StripProps) {
  const { t } = useT();
  const { latest, pending, failed } = useLatestActivity(ticketRef, ticket.id, ticket.commentCount, true, 0);
  const go = (l: LatestActivity | null) => onShowAll(l ? tabOfLatest(l) : "comments");
  return (
    <Card as="section" className="latest-strip" aria-labelledby="latest-title" data-testid="latest-strip">
      <Card.Header title={t("ticket.latest.title")} titleId="latest-title" />
      <Card.Body>
        <div className="latest-row">
          {pending ? <p className="muted" role="status">{t("common.loading")}</p> : null}
          {!pending && failed ? <p role="alert">{t("ticket.latest.loadFailed")}</p> : null}
          {!pending && !failed && !latest ? <p className="muted">{t("ticket.latest.none")}</p> : null}
          {latest ? <LatestItem latest={latest} ticketKey={ticket.key} /> : null}
        </div>
        <div className="latest-actions">
          <Button size="sm" onClick={() => go(latest)}>{t("ticket.latest.showAll")}</Button>
          {ticket.commentCount > 0 ? <Button size="sm" variant="ghost" icon={<Icon name="arrow-down" size="sm" />} onClick={onJumpNewest}>{t("ticket.latest.newest")}</Button> : null}
        </div>
      </Card.Body>
    </Card>
  );
}
