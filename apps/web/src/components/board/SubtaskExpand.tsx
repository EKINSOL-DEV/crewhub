/* A board card with subtasks (CL-111 S4): the toggle under the card and, open, its subtasks as rows. The list is read only when the
   toggle opens (`GET /api/tickets?parent=`), so a board of many cards costs nothing extra. The toggle sits beside the card's link,
   never inside it. A subtask moves on its own ticket page, not on the board. */
import { useId, useState } from "react";
import type { TicketCard } from "../../api/types";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Button } from "../primitives";
import { SubtaskRow } from "../ticket/SubtaskRow";
import { useSubtasks } from "../../api/subtasks";

export function SubtaskExpand({ card }: { card: Pick<TicketCard, "key" | "subtasks"> }) {
  const { t } = useT();
  const [open, setOpen] = useState(false);
  const listId = useId();
  const q = useSubtasks(card.key, open);
  const counts = card.subtasks!;
  return (
    <div className="subtask-expand" data-open={open ? "" : undefined}>
      <Button
        variant="ghost"
        size="sm"
        className="subtask-toggle"
        expanded={open}
        aria-controls={open ? listId : undefined}
        icon={<Icon name="arrow-down" size="sm" />}
        onClick={() => setOpen((v) => !v)}
        data-testid="subtask-toggle"
      >
        {t("subtasks.expandLabel", { done: counts.done, total: counts.total })}
      </Button>
      {open ? (
        <div id={listId} className="subtask-expand-body">
          {q.isPending ? <p className="muted text-sm" role="status">{t("common.loading")}</p> : null}
          {q.isError ? <p className="text-sm" role="alert">{t("subtasks.loadFailed")} <Button size="sm" onClick={() => void q.refetch()}>{t("subtasks.retry")}</Button></p> : null}
          {q.data ? (
            <ul className="list subtask-list" aria-label={t("subtasks.list", { key: card.key })} data-testid="subtask-list">
              {q.data.map((s) => (
                <SubtaskRow key={s.id} sub={s} compact />
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
