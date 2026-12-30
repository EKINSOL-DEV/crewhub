/* Board card (PLAN §6): key, 2-line title, priority (urgent/high), kind, ≤3 label chips + "+n", ≤2 link chips,
   assignee avatar (agents square), waiting-on chip, comment count. The link is the drag handle: dnd-kit's
   activator goes on the anchor, so Enter still opens the ticket and Space lifts it. Right click, the ContextMenu key /
   Shift+F10 and a touch long press open the quick-action menu (TicketContextMenu, CL-20). A read-only card (an archived
   project) is the link only: it cannot be lifted or moved and has no quick-action menu. */
import { askedMe } from "./questions";
import { useDndMonitor } from "@dnd-kit/core";
import { useSortable } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { useEffect, type KeyboardEvent } from "react";
import { Link } from "react-router-dom";
import type { TicketCard as TicketCardData } from "../../api/types";
import { useT } from "../../i18n";
import { Avatar } from "../Avatar";
import { Icon } from "../Icon";
import { Card, Chip, useContextMenu } from "../primitives";
import { isParkStatus, parkHolds } from "../ticket/parkLogic";
import { useRejectDialog } from "../ticket/RejectDialog";
import { TicketContextMenu } from "../ticket/TicketContextMenu";
import { quietMinutes, useMinuteNow } from "../watchdog/format";
import { MilestoneIcon, MiniIcon } from "./icons";
import { UnreadDot } from "./UnreadDot";
import { CardPeek, usePeek } from "./Peek";
import { SubtaskExpand } from "./SubtaskExpand";
import { formatFuture, formatDuration } from "../../lib/time";

const KIND_ICON = { bug: "bug", feature: "feature", question: "question", grill: "question" } as const;
const MAX_LABELS = 3;
const MAX_LINKS = 2;
const DRAG_CLOSES_MENU_PX = 8;

/* The kit's one leading edge per card comes from these attributes, the first that applies wins in CSS: waiting on you >
   waiting on a person > stalled. Needs attention outranks waiting on a person (priority order of the plan), and has a chip
   only: no tangerine edge on a card that needs attention. Awaiting deploy has a chip only too. */
export function cardStateAttrs(card: TicketCardData, meId: string | undefined) {
  const waitingMe = card.waitingOn !== null && card.waitingOn.id === meId;
  return {
    "data-questions": askedMe(card, meId) ? "" : undefined,
    "data-waiting": waitingMe ? "" : undefined,
    "data-waiting-human": card.waitingOnHuman && !waitingMe && card.stall?.state !== "attention" ? "" : undefined,
    "data-stalled": card.stall?.state === "stalled" ? "" : undefined,
    "data-rejected": card.resolution === "rejected" ? "" : undefined,
  };
}

export function CardContent({ card, meId }: { card: TicketCardData; meId: string | undefined }) {
  const { t, lang } = useT();
  const waitingMe = card.waitingOn !== null && card.waitingOn.id === meId;
  const shown = card.labels.slice(0, MAX_LABELS);
  const hidden = card.labels.length - shown.length;
  const kindIcon = card.kind !== "task" ? KIND_ICON[card.kind] : null;
  const now = useMinuteNow();
  const parkedUntil = isParkStatus(card.status) && card.parked && parkHolds(card.parked, now) ? formatFuture(t, card.parked.until, { lang, sentence: true }) : null;
  const stalled = card.stall?.state === "stalled" ? formatDuration(t, quietMinutes(card.stall.quietSince, now)) : null;
  const attention = card.stall?.state === "attention";
  const human = !!card.waitingOnHuman && !waitingMe;
  const asked = (card.openQuestions ?? 0) > 0 && card.waitingOn !== null;
  const questionsText = !asked || !card.waitingOn ? "" : waitingMe
    ? t(card.openQuestions === 1 ? "board.card.questionsYouOne" : "board.card.questionsYouMany", { n: card.openQuestions ?? 0 })
    : t(card.openQuestions === 1 ? "board.card.questionsOtherOne" : "board.card.questionsOtherMany", { n: card.openQuestions ?? 0, name: card.waitingOn.displayName });
  const meta = [
    t("board.card.priority", { priority: t(`priority.${card.priority}`) }),
    asked ? questionsText : null,
    waitingMe && !asked ? t("board.card.waitingOnYou") : null,    human && card.waitingOn ? t("watchdog.card.waitingHuman", { name: card.waitingOn.displayName }) : null,
    attention ? t("watchdog.card.attention") : null,
    card.blocked ? t("board.card.blocked") : null,
    parkedUntil ? t("ticket.park.chip", { until: parkedUntil }) : null,
    card.resolution === "rejected" ? t("board.card.rejectedHint", { reason: card.resolutionReason ?? "" }) : null,
    card.pluginStatus ? t("board.card.pluginStatus", { word: card.pluginStatus.title }) : null,
    stalled ? t("watchdog.card.stalled", { duration: stalled }) : null,
    card.milestone ? t("board.card.milestone", { key: card.milestone.key, title: card.milestone.title }) : null,
    card.held ? t("board.card.prepared") : null,
    card.hasRuleOverrides ? t("board.card.rulesOverridden") : null,
    card.parentKey ? t("subtasks.crumb.hint", { key: card.parentKey }) : null,
    card.subtasks?.total ? t("subtasks.chipHint", { done: card.subtasks.done, total: card.subtasks.total }) : null,
    card.labels.length ? t("board.card.labels", { labels: card.labels.map((l) => l.name).join(", ") }) : null,
  ]
    .filter(Boolean)
    .join(", ");
  return (
    <>
      <span className="kcard-top">
        {card.priority === "urgent" || card.priority === "high" ? <Chip.Priority value={card.priority} bare /> : null}
        <span className="kcard-id">{card.key}</span>
        {card.unread ? <UnreadDot /> : null}
        {card.agentWorking ? (
          <span className="spinner" role="img" aria-label={t("board.card.working", { name: card.assignee?.displayName ?? "" })} title={t("board.card.working", { name: card.assignee?.displayName ?? "" })} />
        ) : null}
        {kindIcon ? (
          <span className="kcard-kind" title={t(`kind.${card.kind}`)}>
            <MiniIcon name={kindIcon} size="sm" />
            <span className="sr-only">{t(`kind.${card.kind}`)}</span>
          </span>
        ) : null}
        {waitingMe ? <span className="dot kcard-dot" title={t("board.card.waitingOnYou")} /> : null}
      </span>
      <span className="kcard-title">{card.title}</span>
      {card.waitingOn || attention || stalled || parkedUntil || card.blocked || card.hasRuleOverrides || card.pluginStatus || card.resolution === "rejected" ? (
        <span className="chip-row kcard-states">
          {card.pluginStatus ? <Chip.Label tone={card.pluginStatus.color} title={t("board.card.pluginStatus", { word: card.pluginStatus.title })}>{card.pluginStatus.title}</Chip.Label> : null}
          {card.resolution === "rejected" ? (
            <span title={t("board.card.rejectedHint", { reason: card.resolutionReason ?? "" })}>
              <Chip.Status value="done" resolution="rejected" />
            </span>
          ) : null}
          {card.blocked ? <Chip.Blocked title={t("board.card.blockedHint")}>{t("board.card.blocked")}</Chip.Blocked> : null}
          {parkedUntil && card.parked ? (
            <Chip icon={<Icon name="clock" size="sm" />} data-testid="card-park-chip" title={t("ticket.park.chipHint", { reason: card.parked.reason })}>{t("ticket.park.chip", { until: parkedUntil })}</Chip>
          ) : null}
          {card.hasRuleOverrides ? <Chip data-testid="card-rules-chip" title={t("board.card.rulesOverriddenHint")}>{t("board.card.rulesOverridden")}</Chip> : null}
          {/* CL-272: questions waiting on a person say who they wait on, so they replace the plain waiting chip. */}
          {asked ? <Chip.Questions mine={waitingMe} title={t("board.card.questionsHint")}>{questionsText}</Chip.Questions> : null}
          {/* Order: waiting on you, needs attention, waiting on a person, stalled, waiting on an agent. */}
          {card.waitingOn && waitingMe && !asked ? <Chip.Waiting me>{t("board.card.waitingOnYou")}</Chip.Waiting> : null}
          {attention ? <Chip.Attention title={t("watchdog.chip.attentionHint")}>{t("watchdog.chip.attention")}</Chip.Attention> : null}
          {card.waitingOn && human && !asked ? <Chip.Waiting human>{t("board.card.waitingOn", { name: card.waitingOn.displayName })}</Chip.Waiting> : null}
          {stalled ? (
            <Chip.Stalled title={t("watchdog.chip.stalledHint", { duration: stalled })}>{t("watchdog.chip.stalled", { duration: stalled })}</Chip.Stalled>
          ) : null}
          {card.waitingOn && !waitingMe && !human && !asked ? <Chip.Waiting>{t("board.card.waitingOn", { name: card.waitingOn.displayName })}</Chip.Waiting> : null}
        </span>
      ) : null}
      {card.milestone || card.held ? (
        <span className="chip-row kcard-states">
          {card.milestone ? (
            <Chip tone="milestone" icon={<MilestoneIcon state={card.milestone.state} size="sm" />} title={card.milestone.title}>
              {card.milestone.key}
            </Chip>
          ) : null}
          {card.held ? (
            <Chip tone="prepared" icon={<MiniIcon name="box" size="sm" />} title={t("board.card.preparedHint")}>
              {t("board.card.prepared")}
            </Chip>
          ) : null}
        </span>
      ) : null}
      {card.parentKey || card.subtasks?.total ? (
        <span className="chip-row kcard-states">
          {card.parentKey ? (
            <Chip className="chip-subtask-of tnum" icon={<MiniIcon name="subtask" size="sm" />} title={t("subtasks.crumb.hint", { key: card.parentKey })}>
              {t("subtasks.chipOf", { key: card.parentKey })}
            </Chip>
          ) : null}
          {card.subtasks?.total ? (
            <Chip className="chip-subtasks tnum" icon={<MiniIcon name="subtask" size="sm" />} title={t("subtasks.chipHint", { done: card.subtasks.done, total: card.subtasks.total })}>
              {t("subtasks.chip", { done: card.subtasks.done, total: card.subtasks.total })}
            </Chip>
          ) : null}
        </span>
      ) : null}
      {card.links.length ? (
        <span className="chip-row kcard-links">
          {card.links.slice(0, MAX_LINKS).map((l) => (
            <Chip.Link type={l.type} key={`${l.type}:${l.ref}`} linkKey={l.ref} hint={l.title ?? l.ref} />
          ))}
        </span>
      ) : null}
      <span className="kcard-foot">
        <span className="chip-row">
          {shown.map((l) => (
            <Chip.Label key={l.id} tone={l.color}>
              {l.name}
            </Chip.Label>
          ))}
          {hidden > 0 ? (
            <Chip title={t("board.card.moreLabels", { n: hidden })}>+{hidden}</Chip>
          ) : null}
        </span>
        {card.links.length ? (
          <span className="kcard-meta" title={t("board.card.links", { n: card.links.length })}>
            <Icon name="link" size="sm" />
            {card.links.length}
          </span>
        ) : null}
        {card.commentCount ? (
          <span className="kcard-meta" title={t("board.card.comments", { n: card.commentCount })}>
            <Icon name="reply" size="sm" />
            {card.commentCount}
          </span>
        ) : null}
        {card.assignee ? (
          <Avatar kind={card.assignee.kind} name={card.assignee.displayName} size="xs" />
        ) : (
          <span className="avatar avatar-system avatar-xs" title={t("board.card.unassigned")}>
            <span className="sr-only">{t("board.card.unassigned")}</span>
          </span>
        )}
      </span>
      <span className="sr-only" id={`${card.id}-meta`}>
        {meta}
      </span>
    </>
  );
}

export function SortableCard({ card, slug, meId, onKeyMove, readOnly = false }: {
  card: TicketCardData; slug: string; meId: string | undefined; onKeyMove: (id: string, key: string) => boolean; readOnly?: boolean;
}) {
  const menu = useContextMenu();
  const reject = useRejectDialog();
  const peek = usePeek(card);
  useEffect(() => {
    if (menu.at) peek.close();
  }, [menu.at, peek.close]); // eslint-disable-line react-hooks/exhaustive-deps -- close is stable
  /* A touch long press lifts the card at 220 ms and opens the menu at 500 ms; once the finger really drags, the menu goes. */
  useDndMonitor({
    onDragStart: peek.close,
    onDragMove: ({ active, delta }) => {
      if (menu.at && active.id === card.id && Math.hypot(delta.x, delta.y) > DRAG_CLOSES_MENU_PX) menu.onClose(false);
    },
  });
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, transform, transition, isDragging } = useSortable({
    id: card.id,
    data: { status: card.status },
    disabled: readOnly,
    /* CL-250: a card that lands in another column after a drop must not run dnd-kit's derived-transform animation: its layout effect sets state
       (`setDerivedtransform`) in the commit of the move, while the optimistic update, the board refetch and the events stream each re-render
       the card again, and prod ended in React error #185 (update depth) there. The cards still slide while sorting (that is `transform`). */
    animateLayoutChanges: () => false,
  });
  /* Read-only: neither the drag instructions nor the "sortable" role description are true of this card. */
  const describedBy = [readOnly ? undefined : attributes["aria-describedby"], `${card.id}-meta`, peek.shown ? peek.id : undefined].filter(Boolean).join(" ");
  const onKeyDown = (e: KeyboardEvent<HTMLAnchorElement>) => {
    if (readOnly) {
      /* Alt+arrow moves nothing here, and must not become the browser's "back"; plain arrows select (BoardView). */
      if (e.altKey && e.key.startsWith("Arrow")) e.preventDefault();
      return;
    }
    menu.bind.onKeyDown(e);
    if (e.defaultPrevented) return;
    if (e.altKey && e.key.startsWith("Arrow")) {
      e.preventDefault(); /* also at a board edge: Alt+Left must not become browser "back" */
      onKeyMove(card.id, e.key);
      return;
    }
    listeners?.onKeyDown?.(e);
  };
  return (
    <li ref={setNodeRef} style={{ transform: CSS.Translate.toString(transform), transition }}>
      <Card
        as={Link}
        variant="kanban"
        ref={setActivatorNodeRef}
        to={`/t/${card.key}`}
        className={isDragging ? "is-dragging" : undefined}
        data-card-id={card.id}
        {...cardStateAttrs(card, meId)}
        draggable={false}
        aria-roledescription={readOnly ? undefined : attributes["aria-roledescription"]}
        aria-describedby={describedBy}
        {...(readOnly ? {} : listeners)}
        {...(readOnly ? {} : menu.bind)}
        {...peek.bind}
        /* dnd-kit's listeners are onMouseDown/onTouchStart/onKeyDown and the menu's are contextmenu, pointer and click
           events: the only shared name is onKeyDown, which both are called from here. */
        onKeyDown={onKeyDown}
      >
        <CardContent card={card} meId={meId} />
      </Card>
      {/* After the card, never inside it: the card is one link, and a button in a link is invalid. */}
      {card.subtasks?.total ? <SubtaskExpand card={card} /> : null}
      <CardPeek card={card} peek={peek} />
      {menu.at && !readOnly ? <TicketContextMenu target={{ ...card, slug }} at={menu.at} onClose={menu.onClose} onReject={reject.ask} /> : null}
      {reject.dialog}
    </li>
  );
}
