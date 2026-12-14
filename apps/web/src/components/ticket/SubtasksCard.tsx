/* The Subtasks card of a ticket page (CL-111 S4): a self-contained Card (header with the progress, the rows, the inline add), so it
   fits any layout of the page. A subtask has no subtasks (one level), so the page shows it for a parent only. Only primitives. */
import { useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import type { Ticket } from "../../api/types";
import { useT } from "../../i18n";
import { ApiError } from "../../api/client";
import { useToast } from "../Toast";
import { Button, Card, Field } from "../primitives";
import { SubtaskMeter } from "./SubtaskMeter";
import { SubtaskRow } from "./SubtaskRow";
import { useAssignable, useCreateSubtask, useSubtasks } from "../../api/subtasks";

const MAX_TITLE = 200;

function AddSubtask({ ticket }: { ticket: Ticket }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const create = useCreateSubtask(ticket.key, ticket.project.slug);
  const people = useAssignable(ticket.project.slug);
  const [title, setTitle] = useState("");
  const [assignee, setAssignee] = useState("");
  const box = useRef<HTMLInputElement>(null);
  const clean = title.trim();
  const submit = () => {
    if (!clean || create.isPending) return;
    create.mutate(
      { title: clean, assigneeId: assignee || null },
      {
        onSuccess: ({ ticket: made }) => {
          setTitle("");
          toast(t("subtasks.added", { key: made.key }));
          box.current?.focus();
        },
        onError: (e) => {
          /* Its own words for the refusals this form can meet; the rest is the server's message. */
          if (e instanceof ApiError && e.code === "carrier_ticket") toast(t("common.error"), t("subtasks.carrier"));
          else if (e instanceof ApiError && e.code === "forbidden" && (e.detail as { field?: string } | null)?.field === "assigneeId") toast(t("common.error"), t("subtasks.assigneeForbidden"));
          else toastError(e);
        },
      },
    );
  };
  return (
    <form className="subtask-add" aria-label={t("subtasks.add")} onSubmit={(e) => { e.preventDefault(); submit(); }} data-testid="subtask-add">
      <Field
        ref={box}
        className="grow"
        size="sm"
        id="subtask-title"
        label={t("subtasks.add")}
        hideLabel
        placeholder={t("subtasks.addPlaceholder")}
        maxLength={MAX_TITLE}
        value={title}
        onChange={(e) => setTitle(e.target.value)}
      />
      <Field control="select" size="sm" id="subtask-assignee" label={t("subtasks.assignee")} hideLabel value={assignee} onChange={(e) => setAssignee(e.target.value)}>
        <option value="">{t("subtasks.assigneeNone")}</option>
        {people.map((p) => (
          <option key={p.id} value={p.id}>{p.displayName}</option>
        ))}
      </Field>
      <Button type="submit" size="sm" variant="primary" disabled={!clean || create.isPending}>
        {t("subtasks.addButton")}
      </Button>
    </form>
  );
}

export function SubtasksCard({ ticket }: { ticket: Ticket }) {
  const { t } = useT();
  const q = useSubtasks(ticket.key);
  const { hash } = useLocation();
  const card = useRef<HTMLElement>(null);
  const loaded = q.isSuccess;
  /* The Done refusal links here (`#subtasks`): scroll to the card once its rows are in. */
  useEffect(() => {
    if (hash === "#subtasks" && loaded) card.current?.scrollIntoView({ block: "start" });
  }, [hash, loaded]);
  const rows = q.data ?? [];
  const counts = ticket.subtasks ?? { total: rows.length, done: rows.filter((r) => r.status === "done").length };
  const closedParent = ticket.status === "done" || !!ticket.archivedAt;
  return (
    <Card as="section" id="subtasks" ref={card} className="block subtasks-card" aria-labelledby="subtasks-title" data-testid="subtasks">
      <Card.Header title={t("subtasks.title")} titleId="subtasks-title" headingLevel={2} action={counts.total > 0 ? <SubtaskMeter counts={counts} /> : undefined} />
      <Card.Body className="subtasks-body">
        {q.isPending ? <p className="muted" role="status">{t("common.loading")}</p> : null}
        {q.isError ? (
          <p role="alert" className="stack">
            {t("subtasks.loadFailed")} <Button size="sm" onClick={() => void q.refetch()}>{t("subtasks.retry")}</Button>
          </p>
        ) : null}
        {loaded && rows.length === 0 ? <p className="muted text-sm" data-testid="subtasks-empty">{t("subtasks.empty")}</p> : null}
        {rows.length > 0 ? (
          <ul className="list subtask-list" aria-label={t("subtasks.list", { key: ticket.key })} data-testid="subtask-list">
            {rows.map((s) => (
              <SubtaskRow key={s.id} sub={s} />
            ))}
          </ul>
        ) : null}
        {!closedParent && counts.done < counts.total ? <p className="muted text-sm" data-testid="subtasks-rule">{t("subtasks.doneRule")}</p> : null}
        {closedParent ? <p className="muted text-sm">{t("subtasks.closedParent")}</p> : <AddSubtask ticket={ticket} />}
      </Card.Body>
    </Card>
  );
}
