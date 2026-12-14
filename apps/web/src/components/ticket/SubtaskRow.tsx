/* One subtask as a row: status, key, title, assignee. A link to the subtask's own ticket page. `compact` is the board's row under a card: its assignee is the icon-only chip (CL-549), the same box in every row, so the chips line up in one column; the ticket page's row shows the name. */
import { Link } from "react-router-dom";
import type { TicketSummary } from "../../api/types";
import { useT } from "../../i18n";
import { Chip } from "../primitives";
import "./subtasks.css";

export function SubtaskRow({ sub, compact = false }: { sub: TicketSummary; compact?: boolean }) {
  const { t } = useT();
  return (
    <li data-testid="subtask-row" data-key={sub.key} data-status={sub.status}>
      <Link
        to={`/t/${sub.key}`}
        className={compact ? "row row-subtask row-subtask-compact" : "row row-subtask"}
        data-rejected={sub.resolution === "rejected" ? "" : undefined}
      >
        <Chip.Status value={sub.status} resolution={sub.resolution} iconOnly />
        <span className="row-id">{sub.key}</span>
        <span className="row-title">{sub.title}</span>
        {sub.assignee ? <Chip.Person person={sub.assignee} iconOnly={compact} /> : compact ? null : <span className="row-meta">{t("subtasks.unassigned")}</span>}
      </Link>
    </li>
  );
}
