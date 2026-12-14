/* CL-487: a project that already exists gets its type's rule template from its Automations page (the New project wizard offers it at creation, CL-437). For an admin on an active
   project, when the type has drafts the project does not have yet: one button that installs them (as drafts, the project's switch untouched) and what it did, the way the wizard
   says it. A type without a template, or a project without a type, gets one plain line. A member or an archived project sees nothing of it. */
import { useState } from "react";
import type { ProjectDraftsOut } from "../../api/types";
import { Button, Card } from "../primitives";
import { useToast } from "../Toast";
import { useT } from "../../i18n";
import { useProjectTypes } from "../../api/projectTypes";
import { useInstallDrafts, useProjectDrafts } from "../../api/automations";

export function RuleTemplate({ slug, writable }: { slug: string; writable: boolean }) {
  const { t } = useT();
  const { toastError } = useToast();
  const found = useProjectDrafts(slug, writable);
  const types = useProjectTypes();
  const install = useInstallDrafts(slug);
  const [result, setResult] = useState<ProjectDraftsOut | null>(null);
  /* Admin on an active project only: anybody else (a member, an archived project), and a read that is loading or failed, sees nothing, as before this existed. */
  if (!writable || !found.data) return null;
  const { type, drafts } = found.data;
  const label = types.find((x) => x.id === type)?.label ?? type ?? "";
  /* CL-489: the server says which drafts it would refuse (`refused`), so a draft the validator refuses is not offered again after a reload or a second visit. */
  const refused = drafts.filter((d) => !d.installed && d.refused);
  const missing = drafts.filter((d) => !d.installed && !d.refused).length;
  const plural = (key: string, n: number) => t(`${key}.${n === 1 ? "one" : "other"}`, { n });
  const done = (result && result.created.length > 0) || refused.length > 0 ? (
    <div className="rule-template-result" role="status" data-testid="rule-template-result">
      {result && result.created.length > 0 ? <p>{plural("automations.template.added", result.created.length)}</p> : null}
      {result && (result.labelsCreated ?? []).length > 0 ? <p data-testid="rule-template-labels">{t(`automations.template.labels.${result.labelsCreated.length === 1 ? "one" : "other"}`, { n: result.labelsCreated.length, names: result.labelsCreated.join(", ") })}</p> : null}
      {refused.map((d) => <p key={d.name} data-testid="rule-refused">{t("automations.template.refused", { name: d.name, reason: d.refused ?? "" })}</p>)}
    </div>
  ) : null;
  if (type === null || drafts.length === 0) {
    return <p className="automations-switch-hint muted text-sm" data-testid="rule-template-none">{type === null ? t("automations.template.noType") : t("automations.template.none", { type: label })}</p>;
  }
  const add = missing > 0;
  if (!add && !done) return null;
  return (
    <Card as="section" aria-label={t("automations.template.add", { type: label })} data-testid="rule-template">
      <Card.Body>
        <div className="rule-template">
          {add ? (
            <>
              <p className="automations-switch-hint muted text-sm">{plural("automations.template.text", missing)}</p>
              <Button variant="primary" disabled={install.isPending} data-testid="rule-template-add"
                onClick={() => install.mutate(undefined, { onSuccess: setResult, onError: toastError })}>{t("automations.template.add", { type: label })}</Button>
            </>
          ) : null}
          {done}
        </div>
      </Card.Body>
    </Card>
  );
}
