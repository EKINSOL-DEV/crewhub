/* CL-474 slice 3: the ticket on a phone (under 40rem). The page (pages/Ticket.tsx) keeps the state and the actions and hands them here; this draws them:
   the title full width with its project under it, the summary chips, the notices, then Details and Activity as two sections (CL-113, design C), the
   latest activity as one line above the bottom bar (CL-290) and the bar (Done, Comment, More). The same hooks and the same Activity, BodyEdit and
   PropertyPanel as the desktop page; nothing new is asked of the API. */
import { useEffect, useState, type ComponentProps, type KeyboardEvent, type MutableRefObject, type ReactNode } from "react";
import { Link, useLocation } from "react-router-dom";
import type { Ticket } from "../../api/types";
import { Activity, type ActivityTab } from "../../components/ticket/Activity";
import { tabOf } from "../../components/ticket/activityTab";
import { AttachmentList } from "../../components/ticket/AttachmentList";
import { LatestStrip } from "../../components/ticket/LatestStrip";
import { NextReview, type NextTarget } from "../../components/ticket/NextReview";
import { ParentLine } from "../../components/ticket/ParentLine";
import { PropertyPanel } from "../../components/ticket/PropertyPanel";
import { ticketKeys } from "../../api/keys";
import { FilesOf } from "../../components/ticket/Rich";
import { BodyEdit, TicketEditProvider, TitleEdit } from "../../components/ticket/TicketEdit";
import { TicketNotices, TicketQuickMeta } from "../../components/ticket/TicketParts";
import type { RichDoc } from "../../components/richtext/RichTextEditor";
import { useT } from "../../i18n";
import "../../components/ticket/ticket.css";
import "../ticket.css";
import { TicketBar } from "./TicketBar";

/* The phone's sections: it opens on Details (the description first); a deep link to a comment or an activity tab opens Activity. */
type Section = "details" | "activity";
const SECTIONS: Section[] = ["details", "activity"];

/* The section a link names: `#subtasks` and `#props` (the "All properties" chip) are in Details, a comment link or `?tab=` in Activity. */
function sectionOf(loc: { search: string; hash: string }): Section | null {
  if (tabOf(loc)) return "activity";
  return loc.hash === "#subtasks" || loc.hash === "#props" ? "details" : null;
}

export interface MobileTicketProps {
  ticketRef: string;
  ticket: Ticket;
  projectName: string;
  tab: ActivityTab;
  onTab: (tab: ActivityTab) => void;
  focusComment: string | null;
  draft: { doc: RichDoc | null; setDoc: (doc: RichDoc | null) => void };
  /** The page calls this when its actions need the Activity section on screen (a reply, "show all activity"). */
  revealActivity: MutableRefObject<() => void>;
  onReply: () => void;
  /** The handle of the Activity section's composer: `onReply` puts the caret there (the page asks it). */
  composerRef?: ComponentProps<typeof Activity>["composerRef"];
  onShowAll: (tab: ActivityTab) => void;
  onJumpNewest: () => void;
  onClosing: () => Promise<void>;
  onClosed: () => void;
  nextTarget: NextTarget;
  onPark: () => void;
  parkNode: ReactNode;
  /** The cards of the Details section between the description and the attachments: grill, blockers, subtasks, checklists, rules, plugins. */
  details: ReactNode;
}

export function MobileTicket({ ticketRef, ticket, projectName, tab, onTab, focusComment, draft, revealActivity, onReply, composerRef, onShowAll, onJumpNewest, onClosing, onClosed, nextTarget, onPark, parkNode, details }: MobileTicketProps) {
  const { t } = useT();
  const location = useLocation();
  const [section, setSection] = useState<Section>(() => sectionOf(location) ?? "details");
  useEffect(() => {
    revealActivity.current = () => setSection("activity");
    return () => { revealActivity.current = () => {}; };
  }, [revealActivity]);
  useEffect(() => {
    const next = sectionOf(location);
    if (!next) return;
    setSection(next);
    /* The target is rendered once its section is: scroll to it then. */
    const id = location.hash.slice(1);
    if (next === "details" && id) setTimeout(() => document.getElementById(id)?.scrollIntoView({ block: "start" }), 0);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- follow every navigation (the key), not each render
  }, [location.key]);
  /* CL-524: a ticket with comments says how many on the Activity tab, so they are one tap away from Details (the Newest button under it goes to the newest). */
  const label: Record<Section, string> = { details: t("ticket.phone.details"), activity: ticket.commentCount > 0 ? t("ticket.phone.activityCount", { count: ticket.commentCount }) : t("ticket.phone.activity") };
  const onKeys = (e: KeyboardEvent<HTMLDivElement>) => {
    const at = SECTIONS.indexOf(section);
    const to = e.key === "ArrowRight" ? at + 1 : e.key === "ArrowLeft" ? at - 1 : e.key === "Home" ? 0 : e.key === "End" ? SECTIONS.length - 1 : null;
    if (to === null) return;
    e.preventDefault();
    const next = SECTIONS[(to + SECTIONS.length) % SECTIONS.length]!;
    setSection(next);
    document.getElementById(`phone-tab-${next}`)?.focus();
  };
  return (
    <main className="page ticket-phone" data-testid="page-ticket" data-phone="">
      <FilesOf attachments={ticket.attachments}>
      <TicketEditProvider key={ticket.id}>
        <article aria-labelledby="ticket-title">
          <TitleEdit ticketRef={ticketRef} ticket={ticket} />
          <p className="ticket-phone-project"><Link to={`/p/${ticket.project.slug}`}>{projectName}</Link></p>
          {ticket.parentKey ? <ParentLine parentKey={ticket.parentKey} /> : null}
          <TicketQuickMeta ticket={ticket} />
          <TicketNotices ticket={ticket} onReply={onReply} />
          <div className="tabs phone-tabs" role="tablist" aria-label={t("ticket.phone.tabs")} onKeyDown={onKeys}>
            {SECTIONS.map((k) => (
              <button
                key={k}
                id={`phone-tab-${k}`}
                className="tab"
                role="tab"
                type="button"
                aria-selected={section === k}
                tabIndex={section === k ? 0 : -1}
                aria-controls={`phone-${k}`}
                onClick={() => setSection(k)}
              >
                {label[k]}
              </button>
            ))}
          </div>
          {section === "details" ? (
            <div role="tabpanel" id="phone-details" aria-labelledby="phone-tab-details" className="stack phone-panel">
              <BodyEdit ticketRef={ticketRef} ticket={ticket} />
              {details}
              <AttachmentList attachments={ticket.attachments} home="ticket" refresh={[ticketKeys.one(ticketRef)]} />
              <PropertyPanel ticketRef={ticketRef} ticket={ticket} compact onReply={onReply} onClosing={onClosing} onClosed={onClosed} onPark={onPark} />
            </div>
          ) : (
            <div role="tabpanel" id="phone-activity" aria-labelledby="phone-tab-activity" className="stack phone-panel">
              <Activity ticketRef={ticketRef} ticket={ticket} tab={tab} onTab={onTab} focusComment={focusComment} focusKey={location.key} draft={draft} composerRef={composerRef} />
            </div>
          )}
        </article>
      </TicketEditProvider>
      </FilesOf>
      <LatestStrip dock ticketRef={ticketRef} ticket={ticket} onShowAll={onShowAll} onJumpNewest={onJumpNewest} />
      <TicketBar
        ticket={ticket}
        onReply={onReply}
        onProperties={() => { setSection("details"); setTimeout(() => document.getElementById("props")?.scrollIntoView({ block: "start" }), 0); }}
        onClosing={onClosing}
        onClosed={onClosed}
        afterDone={<NextReview target={nextTarget} variant="phone" />}
        prompted={nextTarget !== undefined}
        onPark={onPark}
      />
      {parkNode}
    </main>
  );
}
