/* /t/:ref: header, waiting banner, body, attachments and activity (comments + history) in the main column; the side panel (CL-113, design B)
   holds the actions, the latest activity, the blockers and links and the property card.
   Layout follows design/ticket.html; every string goes through i18n. */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Link, useLocation, useParams } from "react-router-dom";
import { useProjects } from "../api/projects";
import { ApiError } from "../api/client";
import { Avatar } from "../components/Avatar";
import { Activity, type ActivityTab } from "../components/ticket/Activity";
import { RequestCard } from "../intake/RequestCard";
import { tabOf } from "../components/ticket/activityTab";
import { AttachmentList } from "../components/ticket/AttachmentList";
import { GrillCard } from "../components/ticket/GrillCard";
import { useTicket } from "../api/tickets";
import { LatestStrip } from "../components/ticket/LatestStrip";
import { TicketNotices, TicketQuickMeta } from "../components/ticket/TicketParts";
import { ParentLine } from "../components/ticket/ParentLine";
import { ProjectPrRepo } from "../components/ticket/TicketKeyLink";
import { SubtasksCard } from "../components/ticket/SubtasksCard";
import { ChecklistCards } from "../components/ticket/ChecklistCard";
import { RulesCard } from "../components/ticket/RulesCard";
import { TicketActions } from "../components/ticket/TicketActions";
import { PropertyPanel } from "../components/ticket/PropertyPanel";
import { TicketUnavailable } from "../components/ticket/TicketUnavailable";
import { Connections } from "../components/ticket/Connections";
import { ProjectTabs } from "../components/board/ProjectHeader";
import { useProjectState } from "../components/board/ArchivedProject";
import { PluginTicketCards } from "../plugins/PluginTicketCards";
import { ticketKeys } from "../api/keys";
import { FilesOf } from "../components/ticket/Rich";
import { BodyEdit, TicketEditProvider, TitleEdit } from "../components/ticket/TicketEdit";
import "../components/ticket/ticket.css";
import { commentFromHash } from "../components/ticket/commentHash";
import { useT } from "../i18n";
import { useShortcutHandler } from "../state/shortcutHandlers";
import { usePageLayout } from "../mobile/layout";
import { MobileTicket } from "../mobile/pages/Ticket";
import { ParkDialog } from "../components/ticket/Park";
import { NextReview, useReviewColumn, type NextTarget } from "../components/ticket/NextReview";
import { boardQuery } from "../api/board";
import { recallBoardFilters } from "../components/board/boardFilters";
import { nextInReview } from "../components/ticket/nextReviewLogic";
import type { RichDoc, RichTextEditorHandle } from "../components/richtext/RichTextEditor";
import { formatAgo, formatMomentSentence } from "../lib/time";

/* CL-251: the texts of the ticket page know the project's repository (a `#534` or `PR 534` links to its pull request). */
export default function TicketPage() {
  const { ref = "" } = useParams();
  const q = useTicket(ref);
  return (
    <ProjectPrRepo slug={q.data?.ticket.project.slug ?? ""}>
      <TicketView />
    </ProjectPrRepo>
  );
}

function TicketView() {
  const { ref = "" } = useParams();
  const { t, lang } = useT();
  const q = useTicket(ref);
  const projects = useProjects();
  const projectState = useProjectState(q.data?.ticket.project.slug ?? ""); /* CL-523: an archived project is in no list; the bar is handed the project itself */
  const location = useLocation();
  const [tab, setTab] = useState<ActivityTab>(() => tabOf(location) ?? "comments");
  const focusComment = commentFromHash(location.hash);
  /* CL-474: under 40rem the phone view (src/mobile) draws the page, from the same state and actions; the layout is picked when the page opens (mobile/layout.ts). */
  const mobile = usePageLayout();
  /* The comment being typed lives here, above the phone/desktop layout switch and the tabs, so neither loses it (CL-113). */
  const [draftOf, setDraftOf] = useState<{ ref: string; doc: RichDoc | null }>({ ref, doc: null });
  const commentDraft = { doc: draftOf.ref === ref ? draftOf.doc : null, setDoc: (doc: RichDoc | null) => setDraftOf({ ref, doc }) };
  /* The phone view tells how to show its Activity section (it has two sections); the desktop page has nothing to reveal. */
  const revealActivity = useRef<() => void>(() => {});
  /* CL-151: the ticket this page session moved from Review to Done: when, the Review column's order from before the move, and the answer
     ("Next in Review", or none left) once it is known from the order AFTER the move; the answer is kept, it does not flip on later refreshes.
     This page is not keyed by the ref, so a change of ref (Next, then Back) drops it here. */
  const qc = useQueryClient();
  const [closed, setClosed] = useState<{ ref: string; id: string; before: string[]; at: number; target?: NextTarget } | null>(null);
  const [seenRef, setSeenRef] = useState(ref);
  if (seenRef !== ref) {
    setSeenRef(ref);
    setClosed(null);
  }
  const closedId = closed?.ref === ref ? closed.id : null;
  const boardSlug = q.data?.ticket.project.slug ?? "";
  const boardFilters = useMemo(() => recallBoardFilters(boardSlug), [boardSlug]); // the filters the board was last shown with
  const review = useReviewColumn(boardSlug, boardFilters, q.data?.ticket.status === "review" || closedId !== null);
  const orderBefore = useRef<string[]>([]);
  const [parkOpen, setParkOpen] = useState(false); // CL-159: the Park dialog
  useEffect(() => {
    const next = tabOf(location);
    if (next) setTab(next);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- follow every navigation (the key), not each render
  }, [location.key]);

  const composer = useRef<RichTextEditorHandle>(null);
  const focusComposer = useCallback(() => {
    setTab("comments");
    revealActivity.current();
    /* The composer only exists on the Comments tab (on a phone: the Activity section): focus it once that panel has rendered. */
    setTimeout(() => {
      composer.current?.focus({ scrollIntoView: { block: "center" } });
    }, 0);
  }, []);
  useShortcutHandler("reply", focusComposer); /* the `r` key (CL-15) */
  /* "Show all activity": the tab that holds the latest item, then the Activity block itself and its tab in focus. */
  const showAllActivity = useCallback((next: ActivityTab) => {
    setTab(next);
    revealActivity.current();
    setTimeout(() => {
      document.getElementById("activity")?.scrollIntoView({ block: "start" });
      document.getElementById(`tab-${next}`)?.focus();
    }, 0);
  }, []);

  /* "Newest comment" (CL-524): the newest threads come first, right under the comment box: open the Comments tab and go to the top of the first thread. */
  const jumpToNewest = useCallback(() => {
    setTab("comments");
    revealActivity.current();
    setTimeout(() => {
      const first = document.querySelector<HTMLElement>("#panel-comments .thread > li");
      if (!first) return;
      first.scrollIntoView({ block: "start" });
      first.tabIndex = -1; /* the focus goes there too, so the keyboard continues from the newest thread */
      first.focus({ preventScroll: true });
    }, 0);
  }, []);

  if (q.isPending)
    return <main className="page" data-testid="page-ticket" aria-busy="true"><p className="muted" role="status">{t("ticket.loading")}</p></main>;
  if (q.isError) {
    const missing = q.error instanceof ApiError && q.error.status === 404;
    return (
      <main className="page" data-testid="page-ticket">
        <TicketUnavailable missing={missing} onRetry={() => void q.refetch()} />
      </main>
    );
  }

  const ticket = q.data.ticket;
  const projectName = projects.data?.projects.find((p) => p.slug === ticket.project.slug)?.name ?? ticket.project.key;

  /* Before a Review to Done the order of the column is needed (after the move the ticket is no longer in it): the loaded one, or fetched now. */
  const onClosing = async () => {
    orderBefore.current = [];
    try {
      const board = review.live ? null : await qc.fetchQuery(boardQuery(boardSlug, boardFilters));
      const live = review.live ?? board?.columns.find((c) => c.status === "review" && (c.column === undefined || c.column === "review"))?.tickets ?? [];
      orderBefore.current = live.map((c) => c.id);
    } catch {
      /* no order, no "Next": it is never guessed */
    }
  };
  /* Called once the move went through. An order that does not hold this ticket (the board hides it, or did not load) offers nothing. */
  const onClosed = () => {
    if (!orderBefore.current.includes(ticket.id)) return;
    setClosed({ ref, id: ticket.id, before: orderBefore.current, at: Date.now() });
    void review.refetch();
  };
  /* Shown from the column as the server has it after the move (a refetch that started after it), never from the cache the move edited. */
  if (closed && closed.ref === ref && closed.target === undefined && ticket.status === "done" && review.live !== null && review.updatedAt >= closed.at) {
    const next = nextInReview(closed.before, closed.id, review.live);
    setClosed({ ...closed, target: next ? { key: next.key } : null });
  }
  const target: NextTarget = closed?.ref === ref && ticket.status === "done" ? closed.target : undefined;
  const nextNode = <NextReview target={target} variant="bar" />;
  const latestNode = <LatestStrip ticketRef={ref} ticket={ticket} onShowAll={showAllActivity} onJumpNewest={jumpToNewest} />;
  const connectionsNode = <Connections ticketRef={ref} ticketId={ticket.id} ticketKey={ticket.key} blockedBy={ticket.blockedBy ?? []} blocking={ticket.blocking ?? []} links={ticket.links} />;
  /* A subtask has no subtasks of its own (one level deep). */
  const subtasksNode = ticket.parentKey ? null : <SubtasksCard ticket={ticket} />;
  /* CL-373 b: the lists rules put on the ticket ("Required by a rule"), under the subtasks */
  const checklistNode = <ChecklistCards ticket={ticket} />;
  /* CL-115: a ticket a person gave rule overrides says so (a chip in the header, and this card). */
  const rulesNode = ticket.ruleOverrides ? <RulesCard ticket={ticket} /> : null;
  /* CL-245: a grill ticket shows its questions with their answer boxes right under the text; CL-272: so does any ticket an agent asked questions on. */
  const grillNode = <GrillCard ticketRef={ref} kind={ticket.kind} />; /* CL-272: any ticket with questions; the card hides itself when an ordinary ticket has none */
  /* CL-856: what a person from outside asked, right under the text it became. */
  const requestNode = <RequestCard ticket={ticket} />;
  /* CL-259: the cards of the plugins that are ON for this project. */
  const pluginsNode = <PluginTicketCards slug={ticket.project.slug} ticketRef={ref} place="main" />;
  const pluginsSideNode = <PluginTicketCards slug={ticket.project.slug} ticketRef={ref} place="side" />; /* CL-521: a card that asks for the side column (the Git card) */

  const parkNode = parkOpen ? <ParkDialog ticket={ticket} onClose={() => setParkOpen(false)} /> : null;
  if (mobile)
    return (
      <MobileTicket
        ticketRef={ref}
        ticket={ticket}
        projectName={projectName}
        tab={tab}
        onTab={setTab}
        focusComment={focusComment}
        draft={commentDraft}
        revealActivity={revealActivity}
        onReply={focusComposer}
        composerRef={composer}
        onShowAll={showAllActivity}
        onJumpNewest={jumpToNewest}
        onClosing={onClosing}
        onClosed={onClosed}
        nextTarget={target}
        onPark={() => setParkOpen(true)}
        parkNode={parkNode}
        details={<>{requestNode}{grillNode}{connectionsNode}{subtasksNode}{checklistNode}{rulesNode}{pluginsNode}{pluginsSideNode}</>}
      />
    );

  return (
    <main className="page" data-testid="page-ticket">
      {/* CL-523: the project's bar exactly as the project views, with a slim second row under it: the ticket's place (in place of the breadcrumb line) and its actions. */}
      <ProjectTabs
        slug={ticket.project.slug}
        search=""
        current="board"
        archived={projectState.archived}
        sub={
          <div className="menu-tabs-sub">
            <ol className="menu-tabs-place" aria-label={t("ticket.breadcrumb")}>
              {ticket.parentKey ? <li><Link to={`/t/${ticket.parentKey}`}>{ticket.parentKey}</Link></li> : null}
              <li aria-current="page">{ticket.key}</li>
            </ol>
            <TicketActions ticketRef={ref} ticket={ticket} onReply={focusComposer} onClosing={onClosing} onClosed={onClosed} onPark={() => setParkOpen(true)} afterDone={nextNode} />
          </div>
        }
      />

      <div className="ticket-host">
      <div className="ticket">
        <FilesOf attachments={ticket.attachments}>
        <TicketEditProvider key={ticket.id}>
        <article aria-labelledby="ticket-title">
          <TitleEdit ticketRef={ref} ticket={ticket} />
          {ticket.parentKey ? <ParentLine parentKey={ticket.parentKey} /> : null}
          <p className="ticket-by">
            <span className="actor">
              <Avatar kind={ticket.createdBy.kind} name={ticket.createdBy.displayName} size="xs" />
              <span className="actor-name">{ticket.createdBy.displayName}</span>
            </span>
            {t("ticket.openedBy", { created: formatMomentSentence(t, ticket.createdAt, { lang }), updated: formatAgo(t, ticket.updatedAt, { sentence: true }) })}
          </p>

          <TicketQuickMeta ticket={ticket} />

          <TicketNotices ticket={ticket} onReply={focusComposer} />

          <BodyEdit ticketRef={ref} ticket={ticket} />

          {requestNode}

          {grillNode}

          {subtasksNode}

          {checklistNode}

          {rulesNode}

          {pluginsNode}

          <AttachmentList attachments={ticket.attachments} home="ticket" refresh={[ticketKeys.one(ref)]} />
          <Activity ticketRef={ref} ticket={ticket} tab={tab} onTab={setTab} focusComment={focusComment} focusKey={location.key} draft={commentDraft} composerRef={composer} />
        </article>
        </TicketEditProvider>
        </FilesOf>
        <PropertyPanel ticketRef={ref} ticket={ticket} onClosing={onClosing} onClosed={onClosed} latest={latestNode} connections={connectionsNode} plugins={<PluginTicketCards slug={ticket.project.slug} ticketRef={ref} place="side" foldable />} />
      </div>
      </div>
      {parkNode}
    </main>
  );
}
