/* The Hand-offs card (CL-37 M7): each hand-off of the milestone, newest first, with one delivery chip per ticket (the
   postman's state of that ticket's message, as it is now) and "Undo" while the server says an undo would pass (every message
   still pending and no ticket changed) and the caller allows it (`canUndo`: a person, an open and unarchived milestone, a
   project that is not archived). An undo that comes too late says why (409 `handoff_final`, `snapshot_stale`). A milestone
   without hand-offs has no card. */
import { useState, type CSSProperties } from "react";
import { ApiError } from "../../api/client";
import type { DeliveryState, HandoffOut, HandoffTicket, Milestone } from "../../api/types";
import { useT } from "../../i18n";
import { Icon, type IconName } from "../Icon";
import { Button, Card, Chip } from "../primitives";
import { ConfirmRow, useConfirm } from "../settings/confirm";
import { useToast } from "../Toast";
import { useHandoffs, useWithdrawHandoff } from "../../api/milestones";
import { formatAgo } from "../../lib/time";

/* Each state of a delivery has its own icon: the chip never reads by colour alone. */
const STATE_ICON: Record<DeliveryState, IconName> = { pending: "clock", claimed: "arrow-right", forwarded: "check", uncertain: "help", unroutable: "alert", obsolete: "x" };

function DeliveryChip({ ticket: k }: { ticket: HandoffTicket }) {
  const { t } = useT();
  if (k.deliveryState === null)
    return (
      <span className="handoff-reason" title={t("handoffs.noDelivery.hint")} data-delivery="none">
        {t("handoffs.noDelivery")}
      </span>
    );
  const state = t(`delivery.${k.deliveryState}`);
  return (
    <Chip tone="delivery" data-state={k.deliveryState} data-delivery={k.deliveryState} icon={<Icon name={STATE_ICON[k.deliveryState]} size="sm" />} title={t("handoffs.delivery", { state })}>
      {state}
    </Chip>
  );
}

function Handoff({ handoff: h, milestone: m, slug, canUndo }: { handoff: HandoffOut; milestone: Milestone; slug: string; canUndo: boolean }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const withdraw = useWithdrawHandoff(slug, m.id);
  const ask = useConfirm();
  const [problem, setProblem] = useState<string | null>(null);
  const undo = () => {
    setProblem(null);
    withdraw.mutate(
      { handoffId: h.id, revision: m.revision },
      {
        onSuccess: () => toast(t("handoffs.undo.done")),
        onError: (e) => {
          if (e instanceof ApiError && e.code === "handoff_final") setProblem(t("error.handoff_final"));
          else if (e instanceof ApiError && e.code === "snapshot_stale") setProblem(t("handoffs.undo.stale"));
          else if (e instanceof ApiError && e.code === "version_conflict") toast(t("milestones.conflict"));
          else toastError(e);
        },
      },
    );
  };
  return (
    <li className="stack" style={{ "--gap": "var(--space-1)" } as CSSProperties} data-handoff={h.id} data-withdrawn={h.withdrawnAt ? "" : undefined}>
      <div className="handoff-head">
        <span className="cluster text-sm" style={{ "--gap": "var(--space-1)" } as CSSProperties}>
          <span>{t(h.count === 1 ? "handoffs.head.one" : "handoffs.head", { n: h.count })}</span>
          <Chip.Person person={h.recipient} />
          <span className="muted">{t("handoffs.by", { name: h.createdBy.displayName, when: formatAgo(t, h.createdAt) })}</span>
        </span>
        {h.withdrawnAt ? (
          <Chip data-testid="handoff-withdrawn">{t("handoffs.withdrawn", { name: h.withdrawnBy?.displayName ?? "" })}</Chip>
        ) : !canUndo ? null : ask.open ? (
          <ConfirmRow confirm={ask} question={t("handoffs.undo.ask")} disabled={withdraw.isPending} onConfirm={undo} />
        ) : h.withdrawable ? (
          <Button size="sm" ref={ask.trigger} disabled={withdraw.isPending} aria-label={t("handoffs.undo.label", { name: h.recipient.displayName })} onClick={ask.ask}>
            {t("handoffs.undo")}
          </Button>
        ) : null}
      </div>
      {problem ? (
        <p className="milestone-error" role="alert" style={{ margin: 0 }} data-testid="handoff-undo-problem">
          {problem}
        </p>
      ) : null}
      <ul className="handoff-list">
        {h.tickets.map((k) => (
          <li key={k.id} className="handoff-item" data-ticket={k.key}>
            <span className="row-id">{k.key}</span>
            <span className="row-title">{k.title}</span>
            <DeliveryChip ticket={k} />
          </li>
        ))}
      </ul>
    </li>
  );
}

export function HandoffsCard({ milestone: m, slug, canUndo }: { milestone: Milestone; slug: string; canUndo: boolean }) {
  const { t } = useT();
  const list = useHandoffs(m.id);
  const handoffs = list.data?.pages.flatMap((p) => p.handoffs) ?? [];
  if (handoffs.length === 0 && !list.isError) return null;
  return (
    <Card aria-labelledby="handoffs-title" data-testid="handoffs-card" style={{ flex: "1 1 100%" }}>
      <Card.Header title={t("handoffs.title")} titleId="handoffs-title" />
      <Card.Body>
        {list.isError && handoffs.length === 0 ? (
          <p className="muted text-sm" role="alert">
            {t("handoffs.loadError")}
          </p>
        ) : (
          <ul className="stack" style={{ listStyle: "none", margin: 0, padding: 0 }}>
            {handoffs.map((h) => (
              <Handoff key={h.id} handoff={h} milestone={m} slug={slug} canUndo={canUndo} />
            ))}
          </ul>
        )}
        {list.hasNextPage ? (
          <div className="list-more">
            <Button size="sm" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
              {t("handoffs.more")}
            </Button>
          </div>
        ) : null}
      </Card.Body>
    </Card>
  );
}
