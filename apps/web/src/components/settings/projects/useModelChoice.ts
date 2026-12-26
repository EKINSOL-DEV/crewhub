/* CL-665 (PR 1): the state and the rules of "which program, model and effort", written once. Five forms ask it (the guided road's Start my assistant, the desktop wizard's assistant step,
   the New project wizard's two lead blocks, the lane's model change); the pure helpers are in `leadFields.ts`, this hook is the state and the rules on top. Every rule in which the forms
   differ is an OPTION, so a form passes its own and behaves as it did; making them equal is a decision for the owner, not for this hook. */
import { useState } from "react";
import type { ModelOut } from "../../../api/types";
import { effortsOf, MODEL_ID, modelsOf, OTHER_MODEL, takesEffort, type Program } from "./leadFields";

export interface ModelChoiceOptions {
  /** The models the programs report (`useModels`); `null` until they are known. */
  models: ModelOut[] | null;
  /** The programs this form offers, in order; the first is the default program. */
  programs: readonly Program[];
  /** The effort when a LISTED model has no effort list (`""` = none): `"medium"` (the owner's rule 1). */
  noEffort: string;
  /** The effort for a PROGRAM that takes no effort at all (opencode, `takesEffort`): none (`""`) by default, so a form's command and line carry no effort. The two assistant forms pass `"medium"`: their setup route needs a word, and they send what they always sent. */
  programNoEffort?: string;
  /** Narrows the efforts offered for the listed ones (`null` = the model takes none): the lane form offers `low, medium, high` only. Default: as listed. */
  efforts?: (listed: string[] | null) => string[] | null;
  /** The model when the program lists none: the "Another model" entry (the default), or `""`. */
  fallbackModel?: string;
  /** What the form starts from when nothing is picked: the lane's or the role's own model and effort (the effort kept while it is offered). A start model the list does not hold starts as
      "Another model" with that id typed (CL-605: never silently replaced by the first listed model). */
  start?: { model?: string; effort?: string };
  /** The form changes something that exists: what `start` does not hold (or the model does not take) stays open (`""`) until a person chooses it, and is never filled in from the list. */
  chosenOnly?: boolean;
}

/** The program, model and effort a form offers (the same validators the lane write uses; a model never starts with a flag character). */
export function useModelChoice({ models, programs, noEffort, programNoEffort = "", efforts: narrow, fallbackModel = OTHER_MODEL, start, chosenOnly = false }: ModelChoiceOptions) {
  const [kindPick, setKind] = useState<Program | null>(null);
  const [modelPick, setModel] = useState<string | null>(null);
  const [typed, setOtherModel] = useState<string | null>(null); // null = nothing typed yet
  const [effortPick, setEffort] = useState<string | null>(null);
  const kind: string = kindPick ?? programs[0] ?? "";
  const kindModels = modelsOf(models, kind);
  const startGiven = start?.model !== undefined && start.model !== "" ? start.model : undefined;
  const startListed = startGiven !== undefined && kindModels.some((m) => m.model === startGiven);
  const startModel = startGiven === undefined ? undefined : startListed ? startGiven : OTHER_MODEL; // CL-605: an unlisted start model is "Another model" with its id typed
  const otherModel = typed ?? (startGiven !== undefined && !startListed ? startGiven : "");
  const model = modelPick ?? startModel ?? (chosenOnly ? "" : kindModels[0]?.model ?? fallbackModel);
  const other = model === OTHER_MODEL;
  const modelId = other ? otherModel.trim() : model;
  const listed = model === "" ? null : effortsOf(models, kind, modelId); // no model yet: no effort to choose either
  const efforts = narrow ? narrow(listed) : listed;
  const effort = !takesEffort(kind) ? programNoEffort
    : chosenOnly && model === "" ? ""
    : efforts === null || efforts.length === 0
    ? noEffort
    : effortPick !== null && efforts.includes(effortPick) ? effortPick
    : start?.effort !== undefined && efforts.includes(start.effort) ? start.effort
    : chosenOnly ? ""
    : efforts.includes("medium") ? "medium" : efforts[0];
  const typeId = (v: string) => { setOtherModel(v); setModel((p) => p ?? OTHER_MODEL); };
  /* The ONE rule of the "Model id" field in every form that has it (CL-665 PR 4): autocomplete and spell-check off, at most 80 characters, shown as typed (a space inside the id makes it wrong,
     only the ends are trimmed for the id that is used). The forms spread these props onto their Field. */
  const idField = { value: otherModel, maxLength: 80, autoComplete: "off", spellCheck: false, onChange: (e: { target: { value: string } }) => typeId(e.target.value) };
  return {
    idField, kind, model, modelId, other, models, effort, efforts, programs, kindModels, otherModel,
    modelBad: modelId === "" || !MODEL_ID.test(modelId),
    setKind: (v: Program) => { setKind(v); setModel(null); setEffort(null); },
    setModel: (v: string) => { setModel(v); setEffort(null); },
    /* typing an id keeps "Another model" chosen (CL-665 PR 3, outside review P2-1): with no model list yet the model is "Another model" only by default, and a list that arrives must not replace what was typed. */
    setOtherModel: typeId, setEffort,
    /** Back to nothing picked or typed (the lane form closes its panel). */
    reset: () => { setKind(null); setModel(null); setOtherModel(null); setEffort(null); },
    /** CL-605: back to the start's model and effort, the program kept (a form that picked a role: the role's model is the new start). */
    clearPicks: () => { setModel(null); setOtherModel(null); setEffort(null); },
  };
}
export type ModelChoiceState = ReturnType<typeof useModelChoice>;
