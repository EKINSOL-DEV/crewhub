/* The pieces of the ticket page that desktop and phone show alike: the summary chips under the title, and the notices (parked, rejected, blocked by a
   rejected ticket, archived, stalled, waiting on me). Moved out of the page so the phone view (src/mobile) draws the same ones. */
import "../board/archive.css";
import { useArchiveActions } from "../board/queries";
import { usePrincipals } from "../../api/principals";
import type { Ticket } from "../../api/types";
import { Button, Card, Chip as ChipPrimitive } from "../primitives";
import { StallNotice } from "../watchdog/StallNotice";
import { AWAITING_DEPLOY_LABEL } from "../watchdog/format";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { ParkChip, ParkNotice, parkOf } from "./Park";
import { formatDay } from "../../lib/time";

/* A ticket in Done or the archive waits on nobody (CL-28): a move to Done is the reply. */
export function useWaitingOnMe(ticket: Ticket): boolean {
  const { principal } = useSession();
  return !!principal && ticket.waitingOn?.id === principal.id && ticket.status !== "done" && !ticket.archivedAt;
}

export function TicketQuickMeta({ ticket }: { ticket: Ticket }) {
  const { t } = useT();
  const waitingOnMe = useWaitingOnMe(ticket);
  return (
    <p className="ticket-quickmeta chip-row" aria-label={t("ticket.summary")}>
      <ChipPrimitive.Status value={ticket.status} resolution={ticket.resolution} />
      {ticket.pluginStatus ? <ChipPrimitive.Label tone={ticket.pluginStatus.color} title={t("board.card.pluginStatus", { word: ticket.pluginStatus.title })}>{ticket.pluginStatus.title}</ChipPrimitive.Label> : null}
      <ParkChip parked={parkOf(ticket)} />
      <span className="chip chip-priority" data-priority={ticket.priority === "normal" ? "medium" : ticket.priority}>
        <ChipPrimitive.Priority value={ticket.priority} bare showLabel />
      </span>
      {ticket.agentWorking ? (
        <ChipPrimitive icon={<span className="spinner" aria-hidden="true" />} data-testid="working-chip">
          {t("ticket.working", { name: ticket.assignee?.displayName ?? "" })}
        </ChipPrimitive>
      ) : null}
      {ticket.assignee ? <ChipPrimitive title={undefined}>{ticket.assignee.displayName}</ChipPrimitive> : null}
      {ticket.waitingOnHuman && ticket.waitingOn && !waitingOnMe ? (
        <ChipPrimitive.Waiting human>{t("watchdog.chip.waitingHuman", { name: ticket.waitingOn.displayName })}</ChipPrimitive.Waiting>
      ) : null}
      {ticket.blocked && ticket.blockedBy?.some((r) => r.active) ? (
        <ChipPrimitive.Blocked title={t("ticket.relations.chipHint", { key: ticket.blockedBy.filter((r) => r.active).map((r) => r.key).join(", ") })}>
          {t("ticket.relations.chip", { key: ticket.blockedBy.filter((r) => r.active).map((r) => r.key).join(", ") })}
        </ChipPrimitive.Blocked>
      ) : null}
      {ticket.labels.some((l) => l.id === AWAITING_DEPLOY_LABEL) ? (
        <ChipPrimitive.Label tone="mist">{t("watchdog.chip.awaitingDeploy")}</ChipPrimitive.Label>
      ) : null}
      {ticket.ruleOverrides ? <ChipPrimitive href="#rules" data-testid="rules-chip" title={ticket.ruleOverrides.keys.join(", ")}>{t("rules.chip", { count: ticket.ruleOverrides.count })}</ChipPrimitive> : null}
      <ChipPrimitive href="#props">{t("ticket.allProperties")}</ChipPrimitive>
    </p>
  );
}

export function TicketNotices({ ticket, onReply }: { ticket: Ticket; onReply: () => void }) {
  const { t } = useT();
  const { principal } = useSession();
  const archiveActions = useArchiveActions();
  const names = new Map(usePrincipals().data?.principals.map((p) => [p.id, p.displayName]));
  const waitingOnMe = useWaitingOnMe(ticket);
  return (
    <>
      {parkOf(ticket) ? <ParkNotice ticket={ticket} canUnpark={principal?.kind === "user"} /> : null}

      {ticket.resolution === "rejected" ? (
        <Card as="section" className="archive-notice" aria-labelledby="rejected-notice-title" data-testid="rejected-notice">
          <Card.Body>
            <p className="archive-notice-text">
              <strong className="archive-notice-title" id="rejected-notice-title">{t("ticket.rejected.title")}</strong>
              <span data-testid="rejected-reason">{ticket.resolutionReason}</span>
              <span className="archive-notice-hint muted text-sm">{t("ticket.rejected.reopen")}</span>
            </p>
          </Card.Body>
        </Card>
      ) : null}

      {ticket.blockedBy?.some((r) => r.active && r.rejected) ? (
        <Card as="section" className="archive-notice" aria-labelledby="blocker-rejected-title" data-testid="blocker-rejected-notice">
          <Card.Body>
            <p className="archive-notice-text">
              <strong className="archive-notice-title" id="blocker-rejected-title">
                {t("ticket.relations.rejectedNotice")}
              </strong>
              <span className="archive-notice-hint muted text-sm">{ticket.blockedBy.filter((r) => r.active && r.rejected).map((r) => r.key).join(", ")}</span>
            </p>
          </Card.Body>
        </Card>
      ) : null}

      {ticket.archivedAt ? (
        <Card as="section" className="archive-notice" aria-labelledby="archive-notice-title" data-testid="archive-notice">
          <Card.Body>
            <p className="archive-notice-text">
              <strong className="archive-notice-title" id="archive-notice-title">
                {t("archive.notice.title", { date: formatDay(ticket.archivedAt) })}
              </strong>
              <span className="archive-notice-hint muted text-sm">{t("archive.notice.text")}</span>
            </p>
            <Button
              size="sm"
              disabled={archiveActions.pending}
              onClick={() => archiveActions.unarchive({ id: ticket.id, key: ticket.key, slug: ticket.project.slug, version: ticket.version, closedAt: ticket.closedAt })}
            >
              {t("archive.unarchive")}
            </Button>
          </Card.Body>
        </Card>
      ) : null}

      {ticket.stallDetail && !ticket.archivedAt && ticket.status === "in_progress" ? <StallNotice ticket={ticket} stall={ticket.stallDetail} names={names} /> : null}

      {waitingOnMe ? (
        <div className="waiting-banner" role="note" data-testid="waiting-banner">
          <span className="dot" aria-hidden="true" />
          <span className="grow"><strong>{t("ticket.waiting.title")}</strong> {t("ticket.waiting.text")}</span>
          <Button size="sm" onClick={onReply}>{t("ticket.waiting.reply")}</Button>
        </div>
      ) : null}
    </>
  );
}
