/* One ticket as the phone's list row (kit row-stack): status icon, the whole title on up to two lines, then `key · project · extra`, and a trail (a priority word or a chevron). */
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import type { TicketSummary } from "../../api/types";
import { useT } from "../../i18n";
import { Icon } from "../../components/Icon";
import { UnreadDot } from "../../components/board/UnreadDot";
import { Chip } from "../../components/primitives";

/* `action` (the archive's Unarchive) goes after the link, never inside it, and replaces the trail. Any ticket-like row (a summary, a card, an archived ticket) fits. */
export function TicketRow({ ticket: k, project, extra, action }: { ticket: Pick<TicketSummary, "key" | "title" | "status" | "resolution" | "priority"> & { pluginStatus?: TicketSummary["pluginStatus"]; unread?: boolean }; project: string; extra?: string; action?: ReactNode }) {
  const { t } = useT();
  const loud = k.priority === "urgent" || k.priority === "high";
  return (
    <li className={action ? "phone-row" : undefined}>
      <Link className="row-stack" to={`/t/${k.key}`}>
        <Chip.Status value={k.status} resolution={k.resolution} iconOnly />
        <span className="row-stack-title">{k.unread ? <UnreadDot /> : null}{k.title}</span>
        <span className="row-stack-meta">{[k.key, k.pluginStatus?.title, project, extra].filter(Boolean).join(" · ")}</span>
        {action ? null : <span className="trail">{loud ? <span className="phone-trail-text">{t(`priority.${k.priority}`)}</span> : <Icon name="chevron-right" />}</span>}
      </Link>
      {action}
    </li>
  );
}
