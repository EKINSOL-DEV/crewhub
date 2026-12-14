/* The "Milestone" row of the properties card (CL-37, M8): a PropMenu to attach, transfer or clear, the "Prepared" chip of a
   held ticket and its "Release" button. Clearing asks for a reason (the detach endpoint writes it to the milestone's log).
   Renders nothing when the project's `milestones` feature is off. */
import { useState } from "react";
import type { Ticket } from "../../api/types";
import { useT } from "../../i18n";
import { MilestoneIcon, MiniIcon } from "../board/icons";
import { Button, Chip, Field } from "../primitives";
import { useToast } from "../Toast";
import { conflictKeys, takesTickets, useDetachTicket, useMilestoneOptions, useMilestonesEnabled } from "../../api/milestones";
import { PropMenu, type PropMenuItem } from "./PropMenu";

const NONE = "";

interface Edits {
  busy: boolean;
  patch: (fields: { milestoneId?: string | null; held?: false }) => void;
}

export function MilestoneProp({ ticketRef, ticket, edits, disabled }: { ticketRef: string; ticket: Ticket; edits: Edits; disabled: boolean }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const slug = ticket.project.slug;
  const on = useMilestonesEnabled(slug);
  const options = useMilestoneOptions(slug, on).data ?? [];
  const detach = useDetachTicket(ticketRef, slug);
  const [detaching, setDetaching] = useState(false);
  const [reason, setReason] = useState("");
  if (!on) return null;

  const current = ticket.milestone ?? null;
  /* A ticket in a done or cancelled milestone stays there (the server refuses moving it out): the menu is off with a hint. */
  const closed = current !== null && !takesTickets(current);
  const busy = disabled || edits.busy || detach.isPending || closed;
  const open = options.filter((m) => m.id !== current?.id).map((m) => ({ id: m.id, key: m.key, title: m.title, state: m.state }));
  const rows = [...(current ? [current] : []), ...open];
  const items: PropMenuItem[] = [
    { value: NONE, text: t("ticket.prop.noMilestone"), checked: current === null, icon: <MilestoneIcon state="none" /> },
    ...rows.map((m) => ({ value: m.id, text: `${m.key} · ${m.title}`, checked: m.id === current?.id, icon: <MilestoneIcon state={m.state} /> })),
  ];
  const currentText = current ? `${current.key} · ${current.title}` : t("ticket.prop.noMilestone");

  const submitDetach = () => {
    if (!current || !reason.trim()) return;
    detach.mutate(
      { milestoneId: current.id, ticketId: ticket.id, version: ticket.version, reason: reason.trim() },
      {
        onSuccess: () => {
          setDetaching(false);
          setReason("");
          toast(t("ticket.saved", { key: ticket.key }));
        },
        onError: (e) => {
          const keys = conflictKeys(e);
          if (keys) toast(t(keys[0]), t(keys[1]));
          else toastError(e);
        },
      },
    );
  };

  return (
    <>
      <dt>{t("ticket.prop.milestone")}</dt>
      <dd>
        <PropMenu
          label={t("ticket.prop.setMilestone")}
          current={currentText}
          tone="milestone"
          triggerData={{ testid: "prop-milestone" }}
          disabled={busy}
          onSelect={(v) => (v === NONE ? setDetaching(true) : edits.patch({ milestoneId: v }))}
          trigger={
            current ? (
              <>
                <MilestoneIcon state={current.state} />
                <span>{current.key}</span>
              </>
            ) : (
              <>
                <MilestoneIcon state="none" />
                <span className="muted">{t("ticket.prop.noMilestone")}</span>
              </>
            )
          }
          items={items}
        />
        {closed && current ? (
          <p className="hint" data-testid="prop-milestone-closed">
            {t("ticket.prop.milestoneClosed", { milestone: current.key })}
          </p>
        ) : null}
        {ticket.held ? (
          <div className="quick-actions" data-testid="prop-prepared">
            <Chip tone="prepared" icon={<MiniIcon name="box" size="sm" />} title={t("ticket.prop.preparedHint")}>
              {t("ticket.prop.prepared")}
            </Chip>
            <Button
              size="sm"
              wrap
              variant="ghost"
              disabled={busy}
              data-testid="prop-release"
              onClick={() => edits.patch({ held: false })}
            >
              {t("ticket.prop.release")}
            </Button>
          </div>
        ) : null}
        {detaching && current ? (
          <form
            className="stack"
            data-testid="prop-detach"
            onSubmit={(e) => {
              e.preventDefault();
              submitDetach();
            }}
          >
            <Field
              size="sm"
              id="prop-detach-reason"
              label={t("ticket.prop.detachReason")}
              hint={t("ticket.prop.detachHint", { key: ticket.key, milestone: current.key })}
              maxLength={200}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              autoFocus
            />
            <div className="quick-actions">
              <Button size="sm" wrap type="submit" variant="primary" disabled={busy || !reason.trim()}>
                {t("ticket.prop.detach")}
              </Button>
              <Button
                size="sm"
                wrap
                variant="ghost"
                onClick={() => {
                  setDetaching(false);
                  setReason("");
                }}
              >
                {t("ticket.prop.detachCancel")}
              </Button>
            </div>
          </form>
        ) : null}
      </dd>
    </>
  );
}
