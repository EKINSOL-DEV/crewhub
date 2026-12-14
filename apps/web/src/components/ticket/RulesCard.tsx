/* The ticket page's Rules card (CL-115): shown only for a ticket a person gave rule overrides, so the override stays visible. It lists
   each overridden rule with the project's value beside it and who set it and when. An admin can edit or clear the overrides: the same
   rule rows as the New ticket page's Advanced, with the project's values as the baseline, saved with the revision the page saw.
   Only people write rules; the server refuses anyone else. */
import { useState } from "react";
import type { Ticket } from "../../api/types";
import { ApiError } from "../../api/client";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Button, Card } from "../primitives";
import { RuleFields, useValueText } from "../rules/RuleFields";
import { usePutTicketRules, useProjectRules, useTicketRules } from "../../api/rules";
import { changedKeys, draftProblems, valuesOf, wireValue, type Values } from "../rules/ruleModel";
import { useToast } from "../Toast";
import { isConflict } from "../../api/errors";
import { useProject } from "../../api/projects";
import { formatAgo } from "../../lib/time";

export function RulesCard({ ticket }: { ticket: Ticket }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const { isAdmin } = useSession();
  const rq = useTicketRules(ticket.key, true);
  const pq = useProjectRules(ticket.project.slug);
  const projectRow = useProject(ticket.project.slug);
  const archived = ticket.archivedAt != null || projectRow.data?.project.archivedAt != null; // an archived ticket or project is read-only
  const put = usePutTicketRules(ticket.key);
  const text = useValueText();
  const [editing, setEditing] = useState(false);
  const [edits, setEdits] = useState<Values>({});
  const data = rq.data;
  if (!data) return null;
  const rules = pq.data?.available ? pq.data.rules : [];
  const projectValues = valuesOf(rules);
  const current: Values = { ...projectValues, ...data.overrides };
  const values: Values = { ...current, ...edits };
  const dirty = changedKeys(rules, current, values);
  const problems = draftProblems(rules, values);
  const blocked = Object.keys(problems).some((k) => dirty.includes(k));
  const done = () => {
    setEditing(false);
    setEdits({});
  };

  function send(overrides: Values) {
    put.mutate({ overrides, revision: data!.revision }, {
      onSuccess: () => {
        done();
        toast(t(Object.keys(overrides).length ? "rules.ticket.saved" : "rules.ticket.cleared"));
      },
      onError: (e) => {
        if (isConflict(e)) {
          done();
          toast(t("project.conflictTitle"), t("rules.ticket.conflict"));
        } else if (e instanceof ApiError && (e.code === "ticket_archived" || e.code === "project_archived")) {
          done();
          toast(t("common.error"), t("rules.ticket.archived"));
        } else toastError(e);
      },
    });
  }
  const save = () =>
    send(Object.fromEntries(rules.filter((r) => changedKeys([r], projectValues, values).length > 0).map((r) => [r.key, wireValue(r, values[r.key])])));

  return (
    <Card as="section" id="rules" aria-labelledby="ticket-rules-title" data-testid="ticket-rules">
      <Card.Header
        title={t("rules.ticket.title")}
        titleId="ticket-rules-title"
        headingLevel={3}
        action={isAdmin && !archived && !editing && rules.length > 0 ? <Button size="sm" onClick={() => setEditing(true)} data-testid="rules-edit">{t("rules.ticket.edit")}</Button> : undefined}
      />
      {editing ? (
        <>
          <Card.Body className="rules-body">
            <RuleFields rules={rules} values={values} baseline={projectValues} onChange={(key, value) => setEdits((e) => ({ ...e, [key]: value }))} disabled={put.isPending} baselineName={t("rules.project")} changedText={t("rules.overridden")} idPrefix="tk" groupLevel={4} />
          </Card.Body>
          <Card.Footer>
            <span className="cluster">
              <Button variant="ghost" size="sm" onClick={done} disabled={put.isPending}>{t("rules.ticket.cancel")}</Button>
              <Button variant="danger" size="sm" onClick={() => send({})} disabled={put.isPending} data-testid="rules-clear">{t("rules.ticket.clear")}</Button>
              <Button variant="primary" size="sm" onClick={save} disabled={dirty.length === 0 || blocked || put.isPending} data-testid="rules-ticket-save">{t("rules.save")}</Button>
            </span>
          </Card.Footer>
        </>
      ) : (
        <>
          <Card.Body>
            <ul className="rule-list">
              {data.rules.filter((r) => r.source === "ticket").map((r) => {
                const rule = rules.find((x) => x.key === r.key);
                const show = (v: typeof r.value) => (rule ? text(rule, v) : String(v));
                return (
                  <li key={r.key} data-rule={r.key}>
                    <span className="rule-list-label">{r.label}</span>
                    <strong>{show(r.value)}</strong>
                    <span className="rule-list-project">{t("rules.ticket.project", { value: show(r.projectValue) })}</span>
                  </li>
                );
              })}
            </ul>
          </Card.Body>
          <Card.Footer>
            {archived ? <span data-testid="rules-archived">{t("rules.ticket.archivedNote")} </span> : null}
            {data.overriddenBy && data.overriddenAt ? t("rules.ticket.by", { by: data.overriddenBy, ago: formatAgo(t, data.overriddenAt, { sentence: true }) }) : null}
          </Card.Footer>
        </>
      )}
    </Card>
  );
}
