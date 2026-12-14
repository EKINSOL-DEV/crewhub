/* Project page, Rules card (CL-115): the review and process rules of the project (review rounds, reviewers, the e2e repeat, the gate
   levels). Today's DEV-RULES values are the defaults; an admin changes them here, and the lead and the builders read them through the
   API. One Save sends the changed rules as a batch (each a compare-and-swap on its revision, all or nothing; a conflict reloads and
   says so). Only people write: an agent cannot, and the server says so. An older server shows "not available", never made-up rows. */
import { useState } from "react";
import { ApiError } from "../../../api/client";
import { useT } from "../../../i18n";
import { RuleFields } from "../../rules/RuleFields";
import { useProjectRules, usePutRules } from "../../../api/rules";
import { changedKeys, defaultsOf, draftProblems, valuesOf, wireValue, type Values } from "../../rules/ruleModel";
import { Button, Card } from "../../primitives";
import { useToast } from "../../Toast";
import { isConflict, isTooLarge } from "../../../api/errors";

export function Rules({ slug, readOnly }: { slug: string; readOnly: boolean }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const q = useProjectRules(slug);
  const put = usePutRules(slug);
  const [edits, setEdits] = useState<Values>({});
  const rules = q.data?.rules ?? [];
  const server = valuesOf(rules);
  const values = { ...server, ...edits };
  const dirty = changedKeys(rules, server, values);
  const problems = draftProblems(rules, values);
  const blocked = Object.keys(problems).some((k) => dirty.includes(k));

  /* Save and Discard disable themselves once nothing is left to send: focus would fall to the page, so it goes to the card's heading. */
  const focusTitle = () => document.getElementById("rules-title")?.focus();

  function save() {
    const changes = rules.filter((r) => dirty.includes(r.key)).map((r) => ({ key: r.key, value: wireValue(r, values[r.key]), revision: r.revision }));
    put.mutate({ changes }, {
      onSuccess: () => {
        setEdits({});
        toast(t("rules.saved", { count: changes.length }));
        focusTitle();
      },
      onError: (e) => {
        if (isConflict(e)) {
          /* The 409 names the rule that moved: only its edit is dropped (the server's value shows), the other edits stay. */
          const moved = e instanceof ApiError && typeof (e.detail as { key?: unknown } | null)?.key === "string" ? (e.detail as { key: string }).key : null;
          setEdits((cur) => (moved === null ? {} : Object.fromEntries(Object.entries(cur).filter(([k]) => k !== moved))));
          toast(t("project.conflictTitle"), t("project.conflictText"));
          focusTitle();
        } else if (isTooLarge(e)) toast(t("common.error"), t("project.features.tooLarge"));
        else toastError(e);
      },
    });
  }

  return (
    <Card as="section" aria-labelledby="rules-title" data-testid="project-rules">
      <Card.Header title={t("rules.title")} titleId="rules-title" titleFocusable />
      <Card.State>{t("rules.help")}</Card.State>
      {q.isPending ? <Card.State role="status">{t("common.loading")}</Card.State> : null}
      {q.isError ? <Card.State role="alert">{t("rules.loadError")}</Card.State> : null}
      {q.data && !q.data.available ? <Card.State data-testid="rules-soon">{t("rules.unavailable")}</Card.State> : null}
      {q.data?.available ? (
        <Card.Body className="rules-body">
          <RuleFields
            rules={rules}
            values={values}
            baseline={defaultsOf(rules)}
            onChange={(key, value) => setEdits((e) => ({ ...e, [key]: value }))}
            disabled={readOnly || put.isPending}
            baselineName={t("rules.default")}
            changedText={t("rules.changed")}
            idPrefix="rules"
          />
        </Card.Body>
      ) : null}
      {q.data?.available && !readOnly ? (
        <Card.Footer>
          <Button variant="ghost" disabled={dirty.length === 0 || put.isPending} onClick={() => { setEdits({}); focusTitle(); }} data-testid="rules-discard">{t("rules.discard")}</Button>
          <Button variant="primary" disabled={dirty.length === 0 || blocked || put.isPending} onClick={save} data-testid="rules-save">{t("rules.save")}</Button>
        </Card.Footer>
      ) : null}
    </Card>
  );
}
