/* Progress tab: the agents' short status lines on this ticket, newest first, paged by cursor ("Load more").
   Live through `ticket.progress` events (state/events.tsx invalidates ["ticket", key]). */
import type { ProgressItem } from "../../api/types";
import { useT } from "../../i18n";
import { Avatar } from "../Avatar";
import { Button, Chip } from "../primitives";
import { useProgress } from "../../api/tickets";
import { displayProgress } from "./progress-text";
import { Time } from "../Time";

/* `testId` lets a copy of the row elsewhere (the latest-activity strip) keep the tab's own test ids unique. */
export function ProgressLine({ item, ticketKey, testId = "progress-item" }: { item: ProgressItem; ticketKey: string; testId?: string }) {
  const { t } = useT();
  return (
    <li className="event-line" data-testid={testId} data-kind={item.kind}>
      <Avatar kind={item.agent.kind} name={item.agent.displayName} size="xs" />
      <strong>{item.agent.displayName}</strong>
      <Chip.Progress kind={item.kind}>{t(`ticket.progress.kind.${item.kind}`)}</Chip.Progress>
      <span title={item.text}>{displayProgress(item.text, ticketKey)}</span>
      <Time iso={item.createdAt} kind="moment" />
    </li>
  );
}

export function ProgressTab({ ticketRef, ticketKey }: { ticketRef: string; ticketKey: string }) {
  const { t } = useT();
  const q = useProgress(ticketRef, true);
  if (q.isPending) return <p className="muted" role="status">{t("common.loading")}</p>;
  if (q.isError) return <p role="alert">{t("ticket.activity.loadFailed")}</p>;
  const items = q.data.pages.flatMap((p) => p.progress);
  return (
    <div>
      {items.length === 0 ? <p className="muted">{t("ticket.progress.empty")}</p> : null}
      {items.length > 0 ? (
        <ol className="thread" data-testid="progress">
          {items.map((p) => (
            <ProgressLine key={p.id} item={p} ticketKey={ticketKey} />
          ))}
        </ol>
      ) : null}
      {q.hasNextPage ? (
        <Button size="sm" className="section-gap" disabled={q.isFetchingNextPage} onClick={() => void q.fetchNextPage()}>
          {t("ticket.activity.more")}
        </Button>
      ) : null}
    </div>
  );
}
