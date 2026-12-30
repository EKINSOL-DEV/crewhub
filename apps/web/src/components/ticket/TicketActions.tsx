/* The ticket's actions (CL-113, CL-523): the status menu, Mark ready, and the buttons of the ticket's state. On the desktop page they sit at the right of the second row under
   the project bar (`.menu-tabs-actions`, kit); on the phone the status menu is the first row of the Details card (PropertyPanel `compact`). */
import type { ReactNode } from "react";
import type { Ticket } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Icon, type IconName } from "../Icon";
import { Button, kitStatus } from "../primitives";
import { ReadyButton } from "../deploy/ReadyButton";
import { useTicketActions, useTicketBusy, type ActionTarget } from "./actions";
import { useRejectDialog } from "./RejectDialog";
import { PropMenu } from "./PropMenu";
import { useTicketEdits } from "./ticketEdits";
import { isParkStatus } from "./parkLogic";
import { statusChoices, usePluginWords } from "./pluginStatus";

export function actionTarget(ticket: Ticket): ActionTarget {
  return { id: ticket.id, key: ticket.key, slug: ticket.project.slug, version: ticket.version, status: ticket.status, resolution: ticket.resolution, pluginStatus: ticket.pluginStatus, priority: ticket.priority, assignee: ticket.assignee, waitingOn: ticket.waitingOn };
}

interface Closing {
  /** CL-151: told once when this moved a Review ticket to Done. */
  onClosing?: () => Promise<void>;
  onClosed?: () => void;
}

/** The status chip and its Menu (a person also rejects from it). It holds the Reject dialog it opens. */
export function StatusMenu({ ticketRef, ticket, onClosing, onClosed }: { ticketRef: string; ticket: Ticket } & Closing) {
  const { t } = useT();
  const edits = useTicketEdits(ticketRef, ticket);
  const actions = useTicketActions();
  const reject = useRejectDialog();
  const flying = useTicketBusy(ticket.id);
  const { principal } = useSession();
  const busy = edits.busy || flying;
  /* An archived ticket keeps its status: anything that would wake a lane is refused (409). */
  const archived = !!ticket.archivedAt;
  const target = actionTarget(ticket);
  const rejected = ticket.status === "done" && ticket.resolution === "rejected";
  const choices = statusChoices(t, ticket, usePluginWords(ticket.project.slug));
  const word = ticket.pluginStatus ?? null;
  const now = rejected ? t("resolution.rejected") : word ? t("ticket.status.withWord", { status: t(`status.${ticket.status}`), word: word.title }) : t(`status.${ticket.status}`);
  return (
    <>
      <PropMenu
        label={t("ticket.prop.setStatus")}
        current={now}
        tone={rejected ? "status-rejected" : "status"}
        triggerData={{ status: kitStatus(ticket.status), testid: "prop-status", ...(rejected ? { resolution: "rejected" } : {}) }}
        wrap={!!word}
        disabled={busy || archived}
        onSelect={(v) => {
          const chosen = choices.find((c) => c.value === v);
          if (v === "rejected") reject.ask(target);
          else if (!chosen) return;
          else if (chosen.status === "done" && rejected) void actions.setStatus(target, "done", chosen.word); /* says "plain Done" out loud */
          else if (chosen.status === "done" && ticket.status === "review") void (onClosing?.() ?? Promise.resolve()).then(() => edits.setStatus("done", onClosed, chosen.word));
          else edits.setStatus(chosen.status, undefined, chosen.word);
        }}
        trigger={
          <>
            <Icon name={rejected ? "x" : (`st-${kitStatus(ticket.status)}` as IconName)} />
            <span>{now}</span>
          </>
        }
        items={[
          ...choices.map((c) => ({
            value: c.value,
            text: c.text,
            checked: c.checked,
            icon: <Icon name={`st-${kitStatus(c.status)}` as IconName} className="status-icon" />,
          })),
          /* Only a person rejects (the server answers an agent 403 `human_only_done`). */
          ...(principal?.kind === "user"
            ? [{ value: "rejected", text: t("actions.rejectItem"), checked: rejected, icon: <Icon name="x" className="status-icon" /> }]
            : []),
        ]}
      />
      {reject.dialog}
    </>
  );
}

/* The desktop group (`.menu-tabs-actions`): the status menu, Mark ready, and per state: in Review Done (primary, or `afterDone` in its place: CL-157 "Next in Review") and Send back,
   in progress Put on hold…, and Comment. Review is where a person decides; only a person closes a ticket. */
export function TicketActions({ ticketRef, ticket, onReply, onPark, afterDone, onClosing, onClosed }: { ticketRef: string; ticket: Ticket; onReply: () => void; onPark?: () => void; afterDone?: ReactNode } & Closing) {
  const { t } = useT();
  const edits = useTicketEdits(ticketRef, ticket);
  const actions = useTicketActions();
  const flying = useTicketBusy(ticket.id);
  const { principal } = useSession();
  const busy = edits.busy || flying;
  const archived = !!ticket.archivedAt;
  const target = actionTarget(ticket);
  const isPerson = principal?.kind === "user";
  const decide = isPerson && ticket.status === "review" && !archived;
  return (
    <div className="menu-tabs-actions" role="group" aria-label={t("ticket.act.label")} data-testid="ticket-actions">
      <StatusMenu ticketRef={ticketRef} ticket={ticket} onClosing={onClosing} onClosed={onClosed} />
      <ReadyButton ticket={ticket} disabled={busy || archived} />
      {decide ? (
        <Button size="sm" variant="primary" icon={<Icon name="check" size="sm" />} disabled={busy} data-testid="act-done" onClick={() => void (async () => { await onClosing?.(); if (await actions.setStatus(target, "done")) onClosed?.(); })()}>
          {t("ticket.act.done")}
        </Button>
      ) : null}
      {afterDone /* CL-157: where Done was, the same height, so the pointer does not move */}
      {decide ? (
        <Button size="sm" disabled={busy} data-testid="act-send-back" onClick={() => void actions.setStatus(target, "in_progress")}>{t("ticket.act.sendBack")}</Button>
      ) : null}
      {isPerson && isParkStatus(ticket.status) && !archived && onPark ? (
        <Button size="sm" disabled={busy} data-testid="act-park" onClick={onPark}>{t(ticket.parked ? "ticket.park.change" : "ticket.park.open")}</Button>
      ) : null}
      <Button size="sm" aria-label={t("ticket.act.comment")} title={t("ticket.act.comment")} icon={<Icon name="reply" size="sm" />} data-testid="act-comment" onClick={onReply}>
        <span className="menu-tabs-act-label">{t("ticket.act.comment")}</span>
      </Button>
    </div>
  );
}
