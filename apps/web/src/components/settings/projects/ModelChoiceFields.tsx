/* CL-665 (the last step): the "which program, model and effort" group of fields, written once. The five forms (the guided road's Start my assistant, the desktop wizard's assistant step, the New project
   wizard's two lead blocks, the lane's model change) each wrote the same Fields by hand; this takes the hook's result and the form's OWN labels, ids and hints and renders them. A composition of the
   Field primitive, not a primitive: no class of its own. SHAPE ONLY: what each form rendered before it renders now, byte for byte; where the forms lay the same fields out differently the difference is
   a prop (`layout`, `programText`, `modelText`, `extraModelOption`, `hints`), never a bent form. */
import type { ReactNode } from "react";
import type { ModelOut } from "../../../api/types";
import { useModelsFailed } from "../../../api/models";
import { useT } from "../../../i18n";
import { Button, Field } from "../../primitives";
import { modelRemark, OTHER_MODEL, type Program } from "./leadFields";
import type { ModelChoiceState } from "./useModelChoice";

/** How a form lays the group out: `choice` = one `guided-choice` box holding program, model, effort and the id (the guided road); `row` = a `form-row` with program (when the group has one), model and effort,
    the id field after it (the desktop wizard's step and both lead blocks); `stack` = model, id, effort one under the other with no wrapper (the lane form). */
export type ModelChoiceLayout = "choice" | "row" | "stack";

export interface ModelChoiceFieldsProps {
  choice: Pick<ModelChoiceState, "kind" | "model" | "modelId" | "models" | "other" | "effort" | "efforts" | "programs" | "kindModels" | "idField" | "setKind" | "setModel" | "setEffort">;
  layout: ModelChoiceLayout;
  /** The ids of the Fields; no `kind` id = the form has no program select in this group (its program select is laid out elsewhere, or it starts one program). */
  ids: { kind?: string; model: string; effort: string; other: string };
  labels: { kind?: string; model: string; otherModel: string; effort: string; modelId: string; noEffort?: string };
  /** The text of a program's option (default: the program's name). */
  programText?: (program: Program) => string;
  /** The text of a listed model's option (default: its label, else its id). */
  modelText?: (model: ModelOut) => string;
  /** The form's own option for no model: first in the list. */
  noModelOption?: ReactNode;
  /** An option between the listed models and "Another model" (the lane form's own model when it is not listed). */
  extraModelOption?: ReactNode;
  hints?: { kind?: string; model?: string };
  disabled?: boolean;
  /** The error line of the "Model id" field. */
  idError?: string;
}

/** CL-968: under the fields, before anything is saved: the list does not hold this name, holds it with other capitals (one press takes the known name), or cannot be read. */
function ModelRemarkLine({ choice, disabled }: Pick<ModelChoiceFieldsProps, "choice" | "disabled">) {
  const { t } = useT();
  const remark = modelRemark(choice.models, useModelsFailed(), choice.kind, choice.modelId);
  if (remark === null) return null;
  const program = t(`tools.${choice.kind as Program}`);
  return <>
    <p className="hint" role="status" data-testid="model-remark" data-why={remark.why}>
      {remark.why === "case" ? t("agents.model.remark.case", { program, model: remark.known }) : t(`agents.model.remark.${remark.why}`, { program })}
    </p>
    {remark.why === "case" ? <div className="notice-actions"><Button size="sm" disabled={disabled} onClick={() => choice.setModel(remark.known)}>{t("agents.model.remark.use", { model: remark.known })}</Button></div> : null}
  </>;
}

export function ModelChoiceFields({ choice, layout, ids, labels, programText = (p) => p, modelText = (m) => m.label ?? m.model, noModelOption, extraModelOption, hints, disabled, idError }: ModelChoiceFieldsProps) {
  const kind = ids.kind === undefined ? null : (
    <Field control="select" id={ids.kind} label={labels.kind} value={choice.kind} disabled={disabled} onChange={(e) => choice.setKind(e.target.value as Program)} hint={hints?.kind}>
      {choice.programs.map((p) => <option key={p} value={p}>{programText(p)}</option>)}
    </Field>
  );
  const model = (
    <Field control="select" id={ids.model} label={labels.model} value={choice.model} disabled={disabled} onChange={(e) => choice.setModel(e.target.value)} hint={hints?.model}>
      {noModelOption}
      {choice.kindModels.map((m) => <option key={m.model} value={m.model}>{modelText(m)}</option>)}
      {extraModelOption}
      <option value={OTHER_MODEL}>{labels.otherModel}</option>
    </Field>
  );
  const effort = choice.efforts !== null && choice.efforts.length > 0 ? (
    <Field control="select" id={ids.effort} label={labels.effort} value={choice.effort} disabled={disabled} onChange={(e) => choice.setEffort(e.target.value)}>
      {choice.effort === "" ? <option value="">{labels.noEffort}</option> : null}
      {choice.efforts.map((x) => <option key={x} value={x}>{x}</option>)}
    </Field>
  ) : null;
  const id = choice.other ? <Field id={ids.other} label={labels.modelId} {...choice.idField} error={idError} /> : null;
  const remark = <ModelRemarkLine choice={choice} disabled={disabled} />;
  if (layout === "choice") return <><div className="guided-choice">{kind}{model}{effort}{id}</div>{remark}</>;
  if (layout === "row") return <><div className="form-row">{kind}{model}{effort}</div>{id}{remark}</>;
  return <>{model}{id}{remark}{effort}</>;
}
