/* The "Required by a rule" cards of a ticket page (CL-373 b): the lists automations put on the ticket, one Card each, in the Subtasks slot. The
   lines are fixed; a PERSON ticks and unticks them (the server refuses an agent key). Nothing is held back by a list: it is a reminder, not a
   gate. Only primitives (Card, Field checkbox, Chip-less) and the subtask meter's own bar. */
import { Link } from "react-router-dom";
import type { Checklist, Ticket } from "../../api/types";
import { useT } from "../../i18n";
import { Card, Field } from "../primitives";
import { useToast } from "../Toast";
import { useTickChecklistItem } from "../../api/tickets";
import { SubtaskMeter } from "./SubtaskMeter";
import { formatAgo } from "../../lib/time";

function List({ ticket, list }: { ticket: Ticket; list: Checklist }) {
  const { t } = useT();
  const { toastError } = useToast();
  const tick = useTickChecklistItem(ticket.key);
  const archived = ticket.archivedAt != null;
  const counts = { total: list.items.length, done: list.items.filter((i) => i.done).length };
  const titleId = `checklist-${list.id}`;
  return (
    <Card as="section" className="block checklist-card" aria-labelledby={titleId} data-testid="checklist">
      <Card.Header title={list.title} titleId={titleId} headingLevel={2} action={<SubtaskMeter counts={counts} />} />
      <Card.Body>
        <ul className="list" aria-label={list.title}>
          {list.items.map((item) => (
            <li key={item.id}>
              <Field
                control="checkbox"
                label={item.text}
                checked={item.done}
                disabled={archived || tick.isPending}
                onChange={(e) =>
                  tick.mutate({ checklistId: list.id, itemId: item.id, done: e.target.checked }, { onError: (err) => toastError(err) })
                }
                hint={item.done && item.doneBy && item.doneAt ? t("checklist.doneBy", { name: item.doneBy.displayName, when: formatAgo(t, item.doneAt, { sentence: true }) }) : undefined}
              />
            </li>
          ))}
        </ul>
        {archived ? <p className="muted text-sm">{t("checklist.archived")}</p> : null}
        <p className="muted text-sm">
          <Link to={`/p/${ticket.project.slug}/automations/${list.automation.id}/edit`} aria-label={t("checklist.ruleLink", { name: list.automation.name })}>
            {t("checklist.byRule", { name: list.automation.name })}
          </Link>
        </p>
      </Card.Body>
    </Card>
  );
}

export function ChecklistCards({ ticket }: { ticket: Ticket }) {
  const lists = ticket.checklists ?? [];
  if (lists.length === 0) return null;
  return (
    <>
      {lists.map((list) => (
        <List key={list.id} ticket={ticket} list={list} />
      ))}
    </>
  );
}
