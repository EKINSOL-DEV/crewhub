/* CL-605 (Q5): the inline "Change model" form of CL-604, lifted out of LaneModel so the lane card and a role row of Settings > Agents > Roles share ONE form: the model and effort Fields
   (ModelChoiceFields over the caller's useModelChoice), the question, and "Yes, set it" / "Cancel". A composition of Button and Field, no primitive and no class of its own (`.lane-model-form`
   is CL-604's). The caller keeps its own button, write, hint and error line. */
import type { ReactNode } from "react";
import { useT } from "../../i18n";
import { Button } from "../primitives";
import { ModelChoiceFields } from "../settings/projects/ModelChoiceFields";
import type { ModelChoiceState } from "../settings/projects/useModelChoice";

export interface ModelChangeFormProps {
  choice: ModelChoiceState;
  /** The Field ids (unique on the page). */
  ids: { model: string; effort: string; other: string };
  /** The model the thing holds now (`""` = none of its own): offered as its own option when the model list does not hold it. */
  current: string;
  /** The question above the buttons, for the model (`…` while the typed id is not one) and the effort. */
  question: (model: string, effort: string) => ReactNode;
  pending: boolean;
  onConfirm: () => void;
  onCancel: () => void;
  testId?: string;
}

export function ModelChangeForm({ choice, ids, current, question, pending, onConfirm, onCancel, testId = "model-confirm" }: ModelChangeFormProps) {
  const { t } = useT();
  const { modelId, effort, efforts, kindModels: known, modelBad: bad, otherModel } = choice;
  const open = choice.model === "" ? "agents.model.none.text" : efforts !== null && efforts.length > 0 && effort === "" ? "agents.model.effort.none.text" : null; // what a person has not chosen yet
  return (
    <div className="lane-model-form" data-testid={testId}>
      <ModelChoiceFields choice={choice} layout="stack" ids={ids}
        labels={{ model: t("agents.model.model"), otherModel: t("agents.model.other"), effort: t("agents.model.effort"), modelId: t("agents.model.modelId"), noEffort: t("agents.model.effort.none") }}
        noModelOption={current === "" ? <option value="">{t("agents.model.none")}</option> : undefined}
        extraModelOption={current !== "" && !known.some((m) => m.model === current) ? <option value={current}>{current}</option> : undefined}
        idError={otherModel.trim() !== "" && bad ? t("agents.model.bad") : undefined} />
      <p>{open ? t(open) : question(bad ? "…" : modelId, effort)}</p>
      <div className="notice-actions">
        <Button variant="primary" size="sm" disabled={bad || open !== null || pending} onClick={onConfirm}>{t("agents.model.confirmYes")}</Button>
        <Button size="sm" onClick={onCancel}>{t("agents.model.confirmNo")}</Button>
      </div>
    </div>
  );
}
