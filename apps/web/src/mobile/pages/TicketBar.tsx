/* The phone's bottom bar on the ticket page (CL-113, design C; CL-474 slice 3): the three things done most, in the thumb's reach: Done (a person,
   a ticket in Review), Comment, and More, which opens a card-sheet with every status (under "Move to", and Rejected… for a person, which asks for the reason), Park, Send back, Copy link and the properties. Fixed to the
   bottom of the screen; the page keeps room for it. Only Button and the card-sheet variant. */
import { useState, type ReactNode } from "react";
import type { Ticket } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Icon, type IconName } from "../../components/Icon";
import { Button, kitStatus, Menu, type MenuItem } from "../../components/primitives";
import { useTicketActions, useTicketBusy } from "../../components/ticket/actions";
import { actionTarget } from "../../components/ticket/TicketActions";
import { useRejectDialog } from "../../components/ticket/RejectDialog";
import { statusChoices as statusRows, usePluginWords, type StatusChoice } from "../../components/ticket/pluginStatus";
import { useToast } from "../../components/Toast";
import { useUnpark } from "../../api/tickets";
import { CardSheet, ChoiceList, type Choice } from "../CardSheet";

export function TicketBar({ ticket, onReply, onProperties, onClosing, onClosed, afterDone, prompted, onPark }: { ticket: Ticket; onReply: () => void; onProperties: () => void; onClosing?: () => Promise<void>; onClosed?: () => void; afterDone?: ReactNode; prompted?: boolean; onPark?: () => void }) {
  const { t } = useT();
  const { principal } = useSession();
  const actions = useTicketActions();
  const unpark = useUnpark(ticket.key);
  const { toastError } = useToast();
  const busy = useTicketBusy(ticket.id);
  const reject = useRejectDialog();
  const [sheet, setSheet] = useState(false);
  const archived = !!ticket.archivedAt;
  const rejected = ticket.status === "done" && ticket.resolution === "rejected";
  const target = actionTarget(ticket);
  const decide = principal?.kind === "user" && ticket.status === "review" && !archived;
  /* A row closes the sheet, then acts. */
  const row = (label: string, icon: ReactNode, run: () => void, disabled = false): MenuItem => ({ label, icon, disabled, onSelect: () => { setSheet(false); run(); } });
  const moreRows: MenuItem[] = [];
  if (principal?.kind === "user" && ticket.status === "in_progress" && !archived && onPark) {
    moreRows.push(row(t(ticket.parked ? "ticket.park.change" : "ticket.park.open"), <Icon name="clock" size="sm" />, onPark));
    if (ticket.parked) moreRows.push(row(t("ticket.park.unpark"), <Icon name="x" size="sm" />, () => { if (!unpark.isPending) unpark.mutate(ticket.version, { onError: toastError }); }, unpark.isPending));
  }
  if (decide) moreRows.push(row(t("ticket.act.sendBack"), <Icon name="arrow-left" size="sm" />, () => void actions.setStatus(target, "in_progress")));
  moreRows.push(row(t("ticket.phone.copyLink"), <Icon name="copy" size="sm" />, () => void actions.copyLink(target)));
  moreRows.push(row(t("ticket.phone.properties"), <Icon name="settings" size="sm" />, onProperties));
  const statuses = statusRows(t, ticket, usePluginWords(ticket.project.slug));
  const pickStatus = ({ status: s, word }: StatusChoice) => {
    setSheet(false);
    void (async () => {
      const closing = s === "done" && ticket.status === "review";
      if (closing) await onClosing?.();
      if ((await actions.setStatus(target, s, word)) && closing) onClosed?.();
    })();
  };
  /* The statuses, then (for a person only: the server answers an agent 403 `human_only_done`) Rejected: the same row and the same reason dialog as the desktop status menu. */
  const statusChoices: Choice[] = statuses.map((c) => ({ value: c.value, label: c.text, icon: `st-${kitStatus(c.status)}` as IconName }));
  if (principal?.kind === "user") statusChoices.push({ value: "rejected", label: t("actions.rejectItem"), icon: "x" });
  const pickChoice = (v: string) => {
    if (v === "rejected") {
      setSheet(false);
      if (!rejected) reject.ask(target);
    } else {
      const chosen = statuses.find((c) => c.value === v);
      if (chosen) pickStatus(chosen);
    }
  };
  return (
    <div className="phone-bar" role="toolbar" aria-label={t("ticket.act.label")} data-testid="phone-bar">
      {/* Distinct keys: Comment becoming the main button is a new element, not Done recoloured (no colour tween under the eye or under axe). */}
      {decide ? (
        <Button key="done" variant="primary" className="phone-bar-main" icon={<Icon name="check" size="sm" />} disabled={busy} data-testid="act-done" onClick={() => void (async () => { await onClosing?.(); if (await actions.setStatus(target, "done")) onClosed?.(); })()}>
          {t("ticket.act.done")}
        </Button>
      ) : null}
      {afterDone}
      <Button key={decide || prompted ? "comment-second" : "comment-main"} variant={decide || prompted ? "default" : "primary"} className={decide || prompted ? undefined : "phone-bar-main"} data-testid="act-comment" onClick={onReply}>{t("ticket.act.comment")}</Button>
      <Button className="phone-bar-more" iconOnly icon={<Icon name="more" />} aria-label={t("ticket.phone.more")} aria-haspopup="dialog" data-testid="phone-more" onClick={() => setSheet(true)} />
      {sheet ? (
        <CardSheet title={t("ticket.phone.more")} onClose={() => setSheet(false)}>
          {/* An archived ticket keeps its status (the server refuses a move): the sheet offers no status rows for it, as the properties card does not. */}
          {archived ? null : (
            <ChoiceList
              title={t("ticket.prop.status")}
              heading={t("actions.moveTo")}
              choices={statusChoices}
              value={rejected ? "rejected" : (ticket.pluginStatus?.id ?? ticket.status)}
              onPick={pickChoice}
            />
          )}
          <Menu trigger="list" mode="action" name={t("ticket.phone.more")} items={moreRows} />
        </CardSheet>
      ) : null}
      {reject.dialog}
    </div>
  );
}
