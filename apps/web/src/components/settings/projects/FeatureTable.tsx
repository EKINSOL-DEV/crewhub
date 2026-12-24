/* CL-849: Project settings → Features, the one table (CL-844 analysis 7.1): every switch of the project, from the four systems, with its version, channel, state, default and revision.
   A switch is written through the one route (api/featureStates.ts), which calls the system that owns the feature, so each keeps its permission, its revision check and its disable guard; a refusal shows the server's
   own sentence (`ApiError.message`; only this table does so, the shared `toastError` is unchanged). Chips are the existing variants: `chip-model` (version), `chip-label` (channel), `chip-dot` (state). */
import type { CatalogueEntryOut } from "../../../api/types.generated";
import { useT } from "../../../i18n";
import { formatDay } from "../../../lib/time";
import { isConflict, isTooLarge } from "../../../api/errors";
import { useFeatureStates, useSwitchFeatureState } from "../../../api/featureStates";
import { Card, Chip, Field } from "../../primitives";
import { useToast } from "../../Toast";
import { Listening, useListening } from "../../../plugins/Listening";

const CHANNEL_TONE = { stable: "ink", beta: "circle", alpha: "tangerine", nightly: "mist", experimental: "coral" } as const;

const LEFT_OUT_WAITS = "project.features.leftOut.waits";
/** The line for a built-in whose package was left out. A feature that goes on says that first; one that waits for its package says both in one line, in the place of the reason. */
export function leftOutKey(entry: Pick<CatalogueEntryOut, "leftOut" | "value" | "reason">): string | null {
  if (entry.leftOut == null) return null;
  if (entry.value !== true) return "project.features.leftOut.folder";
  if (entry.reason == null || entry.reason === "package_slow") return "project.features.leftOut.works";
  return entry.reason === "package_unavailable" ? LEFT_OUT_WAITS : "project.features.leftOut.folder";
}

function FeatureStateRow({ slug, entry, labels, readOnly }: { slug: string; entry: CatalogueEntryOut; labels: Map<string, string>; readOnly: boolean }) {
  const { t } = useT();
  const { toast } = useToast();
  const put = useSwitchFeatureState(slug);
  /* A value that is not a boolean is never shown as off: the row says it is unavailable and its switch stays disabled. */
  const known = typeof entry.value === "boolean";
  const on = entry.value === true;
  /* The server says whether an ON switch works (`reason`); any reason but `package_slow` makes the chip "On, not working" and the hint names the blocking features, when there are any. */
  const inactive = on && entry.reason != null && entry.reason !== "package_slow";
  const needs = (entry.blockedBy ?? []).map((id) => labels.get(id) ?? id).join(", ");
  const reasonKey = `project.features.reason.${entry.reason}`;
  const reasonText = entry.reason == null ? null : t(reasonKey, { needs }) !== reasonKey ? t(reasonKey, { needs }) : t("project.features.reason.other");
  const leftOut = leftOutKey(entry);
  const write = (enabled: boolean, listens: boolean) =>
    put.mutate({ entry, enabled, listens }, {
      onSuccess: () => toast(t("project.features.saved", { label: entry.label, state: t(enabled ? "project.features.on" : "project.features.off") })),
      onError: (e) => {
        /* The server's own sentence (not the translated text a code may have): a refusal such as `feature_in_use` says what blocks, as the server words it. Only this table does so. */
        if (isConflict(e)) toast(t("project.conflictTitle"), t("project.conflictText"));
        else if (isTooLarge(e)) toast(t("common.error"), t("project.features.tooLarge"));
        else toast(t("common.error"), e instanceof Error ? e.message : undefined);
      },
    });
  const asked = useListening(entry, on, write);
  const mayChange = !readOnly && known && entry.canChange === true;
  const stateTone = !known ? "unknown" : inactive ? "maybe" : on ? "done" : "idle";
  const stateText = !known ? "unavailable" : inactive ? "waiting" : on ? "active" : "off";
  return (
    <tr data-feature={entry.id}>
      <td data-label={t("project.features.col.feature")}>
        {entry.label}
        {on && reasonText && leftOut !== LEFT_OUT_WAITS ? <p className="hint">{reasonText}</p> : null}
        {entry.removed ? <p className="hint">{t("project.features.removed", { date: formatDay(entry.removed.removedAt), reason: entry.removed.reason })}</p> : null}
        {leftOut ? <p className="hint">{t(leftOut, { id: entry.id })}</p> : null}
        <Listening asked={asked} admin={mayChange} busy={put.isPending} testId={`feature-listening-${entry.id}`} />
      </td>
      <td data-label={t("project.features.col.value")}>
        <Field
          control="checkbox"
          label={<span className="sr-only">{t("project.features.toggle", { label: entry.label })}</span>}
          checked={on}
          disabled={!mayChange || put.isPending}
          onChange={() => asked.toggle(!on)}
          data-testid={`feature-${entry.system === "features" ? entry.key : entry.id}`}
        />
      </td>
      <td data-label={t("project.features.col.version")}>{entry.meta ? <Chip className="chip-model">{entry.meta.version}</Chip> : null}</td>
      <td data-label={t("project.features.col.channel")}>{entry.meta ? <Chip.Label tone={CHANNEL_TONE[entry.meta.channel]}>{t(`project.features.channel.${entry.meta.channel}`)}</Chip.Label> : null}</td>
      <td data-label={t("project.features.col.state")}>
        <Chip.Dot tone={stateTone}>{t(`project.features.state.${stateText}`)}</Chip.Dot>
      </td>
      <td data-label={t("project.features.col.default")}>{typeof entry.default === "boolean" ? t(entry.default ? "project.features.on" : "project.features.off") : t("project.features.state.unavailable")}</td>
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
