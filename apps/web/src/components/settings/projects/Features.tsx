/* Project page, Features card (Amendment A1): one row per feature the server knows (label, default, current value, revision), an
   admin turns a boolean on or off; each save is a compare-and-swap on the revision shown (409 reloads, 413 says so). A server
   without the endpoint shows "available soon", never made-up rows. Saving refreshes the releases UI's own copy. */
import { useEffect, useState } from "react";
import type { FeatureOut } from "../../../api/types";
import { useT } from "../../../i18n";
import { useCapacity } from "../../../api/features";
import { LimitEditor } from "../../agents/AgentLimits";
import { Button, Card, Field } from "../../primitives";
import { useToast } from "../../Toast";
import { isConflict, isTooLarge } from "../../../api/errors";
import { useFeaturesAdmin, usePutFeature } from "../../../api/projects";

function FeatureRow({ slug, feature, readOnly }: { slug: string; feature: FeatureOut; readOnly: boolean }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const put = usePutFeature(slug);
  const on = feature.value === true;
  const toggle = () =>
    put.mutate({ key: feature.key, value: !on, revision: feature.revision }, {
      onSuccess: () => toast(t("project.features.saved", { label: feature.label, state: t(on ? "project.features.off" : "project.features.on") })),
      onError: (e) => {
        if (isConflict(e)) toast(t("project.conflictTitle"), t("project.conflictText"));
        else if (isTooLarge(e)) toast(t("common.error"), t("project.features.tooLarge"));
        else toastError(e);
      },
    });
  return (
    <tr data-feature={feature.key}>
      <td>{feature.label}</td>
      <td>
        <Field
          control="checkbox"
          label={<span className="sr-only">{t("project.features.toggle", { label: feature.label })}</span>}
          checked={on}
          disabled={readOnly || put.isPending}
          onChange={toggle}
          data-testid={`feature-${feature.key}`}
        />
      </td>
      <td>{t(feature.default === true ? "project.features.on" : "project.features.off")}</td>
      <td className="cell-mono">{feature.revision === 0 ? t("project.features.never") : feature.revision}</td>
    </tr>
  );
}

/* An `int` feature (CL-88: the most agents live at once in the project) is no switch: it has its own number editor under the table. */
function LimitRow({ slug, feature, readOnly }: { slug: string; feature: FeatureOut; readOnly: boolean }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const put = usePutFeature(slug);
  const capacity = useCapacity();
  const mine = capacity.data?.projects.find((p) => p.slug === slug);
  return (
    <Card.Body data-feature={feature.key}>
      <LimitEditor
        label={t("agentLimit.projectLabel")}
        feature={feature}
        live={mine?.live ?? null}
        suggestion={capacity.data?.suggestion.project ?? null}
        threads={capacity.data?.threads ?? null}
        readOnly={readOnly}
        pending={put.isPending}
        onSave={(value) =>
          put.mutate({ key: feature.key, value, revision: feature.revision }, {
            onSuccess: () => { toast(t("agentLimit.savedProject", { label: feature.label })); },
            onError: (e) => {
              if (isConflict(e)) toast(t("project.conflictTitle"), t("project.conflictText"));
              else if (isTooLarge(e)) toast(t("common.error"), t("project.features.tooLarge"));
              else toastError(e);
            },
          })
        }
        testId={`feature-${feature.key}`}
      />
    </Card.Body>
  );
}

/* CL-498 S9: `report_retention_days` is an `int`, but not an agent limit: reports older than this many days are ARCHIVED once a day (never deleted); "keep for ever" is `null`. */
function RetentionRow({ slug, feature, readOnly }: { slug: string; feature: FeatureOut; readOnly: boolean }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const put = usePutFeature(slug);
  const min = feature.minimum ?? 7;
  const max = feature.maximum ?? 3650;
  const [forever, setForever] = useState(feature.value === null);
  const [days, setDays] = useState(String(typeof feature.value === "number" ? feature.value : feature.default ?? 90));
  /* Another administrator may save while this is open: when the setting's revision changes on refetch, the editor takes the new value (never saves its stale one over it). */
  useEffect(() => {
    setForever(feature.value === null);
    setDays(String(typeof feature.value === "number" ? feature.value : feature.default ?? 90));
  }, [feature.revision, feature.value, feature.default]);
  const number = Number(days);
  const valid = forever || (Number.isInteger(number) && number >= min && number <= max);
  const save = () =>
    put.mutate({ key: feature.key, value: forever ? null : number, revision: feature.revision }, {
      onSuccess: () => toast(t("project.features.saved", { label: feature.label, state: forever ? t("project.features.retention.forever") : t("project.features.retention.days", { n: number }) })),
      onError: (e) => {
        if (isConflict(e)) toast(t("project.conflictTitle"), t("project.conflictText"));
        else toastError(e);
      },
    });
  return (
    <Card.Body data-feature={feature.key}>
      <Card.State>{t("project.features.retention.help")}</Card.State>
      <div className="retention-row">
        <Field
          label={feature.label}
          type="number"
          min={min}
          max={max}
          value={days}
          disabled={readOnly || forever || put.isPending}
          onChange={(e) => setDays(e.target.value)}
          hint={t("project.features.retention.range", { min, max })}
          error={valid ? undefined : t("project.features.retention.invalid", { min, max })}
        />
        <Field control="checkbox" label={t("project.features.retention.foreverLabel")} checked={forever} disabled={readOnly || put.isPending} onChange={(e) => setForever(e.target.checked)} />
        <Button variant="primary" size="sm" disabled={readOnly || !valid || put.isPending} onClick={save}>{t("common.save")}</Button>
      </div>
    </Card.Body>
  );
}

export function Features({ slug, readOnly }: { slug: string; readOnly: boolean }) {
  const { t } = useT();
  const q = useFeaturesAdmin(slug);
  return (
    <Card as="section" aria-labelledby="features-title" data-testid="project-features">
      <Card.Header title={t("project.features")} titleId="features-title" />
      <Card.State>{t("project.features.help")}</Card.State>
      {q.isPending ? <Card.State role="status">{t("common.loading")}</Card.State> : null}
      {q.isError ? <Card.State role="alert">{t("project.features.loadError")}</Card.State> : null}
      {q.data && !q.data.available ? <Card.State data-testid="features-soon">{t("project.features.unavailable")}</Card.State> : null}
      {q.data?.available && q.data.features.some((f) => f.type !== "int") ? (
        <div className="table-wrap">
          <table className="table features-table" aria-labelledby="features-title">
            <thead>
              <tr>
                <th>{t("project.features.col.feature")}</th>
                <th>{t("project.features.col.value")}</th>
                <th>{t("project.features.col.default")}</th>
                <th>{t("project.features.col.revision")}</th>
              </tr>
            </thead>
            <tbody>{q.data.features.filter((f) => f.type !== "int").map((f) => <FeatureRow key={f.key} slug={slug} feature={f} readOnly={readOnly} />)}</tbody>
          </table>
        </div>
      ) : null}
      {q.data?.available ? q.data.features.filter((f) => f.type === "int").map((f) => (f.key === "report_retention_days" ? <RetentionRow key={f.key} slug={slug} feature={f} readOnly={readOnly} /> : <LimitRow key={f.key} slug={slug} feature={f} readOnly={readOnly} />)) : null}
    </Card>
  );
}
