/* One latest-activity item as a one-line thread row: the same rows the Progress and History tabs draw, or the last comment's
   excerpt. Used by the top of the ticket page and by the board peek. */
import { useT } from "../../i18n";
import { Avatar } from "../Avatar";
import { Chip } from "../primitives";
import { HistoryLine } from "./History";
import { type LatestActivity } from "./latest";
import { ProgressLine } from "./Progress";
import { Time } from "../Time";

export function LatestItem({ latest, ticketKey, short }: { latest: LatestActivity; ticketKey: string; short?: boolean }) {
  const { t } = useT();
  return (
    <ol className="thread" data-testid="latest-item" data-kind={latest.kind}>
      {latest.kind === "progress" ? <ProgressLine item={latest.item} ticketKey={ticketKey} testId="latest-progress" /> : null}
      {latest.kind === "history" ? <HistoryLine item={latest.item} testId="latest-history" short={short} /> : null}
      {latest.kind === "comment" ? (
        <li className="event-line">
          <Avatar kind={latest.comment.author.kind} name={latest.comment.author.displayName} size="xs" />
          <strong>{latest.comment.author.displayName}</strong>
          <Chip>{t("ticket.latest.comment")}</Chip>
          <span>{latest.comment.excerpt ?? ""}</span>
          <Time iso={latest.comment.at} kind="moment" />
        </li>
      ) : null}
    </ol>
  );
}
