/* CL-849: Project settings → Features, the one table (CL-844 analysis 7.1): every switch of the project, from the four systems, with its version, channel, state, default and revision.
   A switch is written through the route of its own system (api/featureStates.ts), so each keeps its permission, its revision check and its disable guard; a refusal shows the server's
   own sentence. Chips are the existing variants: `chip-model` (version), `chip-label` (channel), `chip-dot` (state). */
import type { CatalogueEntryOut } from "../../../api/types.generated";
import { useT } from "../../../i18n";
import { isConflict, isTooLarge } from "../../../api/errors";
import { useFeatureStates, useSwitchFeatureState } from "../../../api/featureStates";
import { Card, Chip, Field } from "../../primitives";
import { useToast } from "../../Toast";

const CHANNEL_TONE = { stable: "ink", beta: "circle", alpha: "tangerine", nightly: "mist", experimental: "coral" } as const;

function FeatureStateRow({ slug, entry, labels, readOnly }: { slug: string; entry: CatalogueEntryOut; labels: Map<string, string>; readOnly: boolean }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const put = useSwitchFeatureState(slug);
  const on = entry.value === true;
  const waiting = on && entry.reason === "dependency_off";
  const needs = (entry.meta?.dependencies ?? []).map((d) => labels.get(d.id) ?? d.id).join(", ");
  const toggle = () =>
    put.mutate({ entry, enabled: !on }, {
      onSuccess: () => toast(t("project.features.saved", { label: entry.label, state: t(on ? "project.features.off" : "project.features.on") })),
      onError: (e) => {
        if (isConflict(e)) toast(t("project.conflictTitle"), t("project.conflictText"));
        else if (isTooLarge(e)) toast(t("common.error"), t("project.features.tooLarge"));
        else toastError(e);
      },
    });
  return (
    <tr data-feature={entry.id}>
      <td data-label={t("project.features.col.feature")}>
        {entry.label}
        {waiting ? <p className="hint">{t("project.features.waiting", { needs })}</p> : null}
      </td>
      <td data-label={t("project.features.col.value")}>
        <Field
          control="checkbox"
          label={<span className="sr-only">{t("project.features.toggle", { label: entry.label })}</span>}
          checked={on}
          disabled={readOnly || entry.canChange !== true || put.isPending}
          onChange={toggle}
          data-testid={`feature-${entry.system === "features" ? entry.key : entry.id}`}
        />
      </td>
      <td data-label={t("project.features.col.version")}>{entry.meta ? <Chip className="chip-model">{entry.meta.version}</Chip> : null}</td>
      <td data-label={t("project.features.col.channel")}>{entry.meta ? <Chip.Label tone={CHANNEL_TONE[entry.meta.channel]}>{t(`project.features.channel.${entry.meta.channel}`)}</Chip.Label> : null}</td>
      <td data-label={t("project.features.col.state")}>
        <Chip.Dot tone={waiting ? "maybe" : on ? "done" : "idle"}>{t(waiting ? "project.features.state.waiting" : on ? "project.features.state.active" : "project.features.state.off")}</Chip.Dot>
      </td>
      <td data-label={t("project.features.col.default")}>{t(entry.default === true ? "project.features.on" : "project.features.off")}</td>
      <td className="cell-mono" data-label={t("project.features.col.revision")}>{entry.revision === 0 ? t("project.features.never") : entry.revision}</td>
    </tr>
  );
}

export function FeatureTable({ slug, readOnly }: { slug: string; readOnly: boolean }) {
  const { t } = useT();
  const q = useFeatureStates(slug);
  const labels = new Map((q.data ?? []).map((e) => [e.id, e.label]));
  return (
    <>
      {q.isPending ? <Card.State role="status">{t("common.loading")}</Card.State> : null}
      {q.isError ? <Card.State role="alert">{t("project.features.loadError")}</Card.State> : null}
      {q.data && q.data.length > 0 ? (
        <div className="table-wrap">
          <table className="table table-stack features-table" aria-labelledby="features-title">
            <thead>
              <tr>
                <th>{t("project.features.col.feature")}</th>
                <th>{t("project.features.col.value")}</th>
                <th>{t("project.features.col.version")}</th>
                <th>{t("project.features.col.channel")}</th>
                <th>{t("project.features.col.state")}</th>
                <th>{t("project.features.col.default")}</th>
                <th>{t("project.features.col.revision")}</th>
              </tr>
            </thead>
            <tbody>{q.data.map((e) => <FeatureStateRow key={`${e.system}:${e.id}`} slug={slug} entry={e} labels={labels} readOnly={readOnly} />)}</tbody>
          </table>
        </div>
      ) : null}
    </>
  );
}
