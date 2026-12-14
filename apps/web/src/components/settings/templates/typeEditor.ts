/* The project type editor's pure rules (CL-377 S2): the id a name becomes and what keeps a type from being saved. The server checks the same again. */
import { KINDS, type ProjectTypeOut } from "../../../api/types";

export const TYPE_ID = /^[a-z][a-z0-9-]{0,31}$/;

/** The id a type's name becomes: lower case, each run of other characters one "-", at most 32 long, starting with a letter; "" when the name has no letters to make one from. */
export function idFromLabel(label: string): string {
  const id = label
    .normalize("NFKD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^[^a-z]+/, "")
    .slice(0, 32)
    .replace(/-+$/, "");
  return TYPE_ID.test(id) ? id : "";
}

export type TypeProblem = "nameEmpty" | "explainerEmpty" | "nameNoLetters" | "nameTaken" | "nameBuiltin" | "defaultMissing";

/** What stops a NEW or edited made type from being saved. `others` = every other type (archived ones too); `defaultChoice` null = not chosen yet ("" is "No template"). */
export function typeProblems(label: string, explainer: string, defaultChoice: string | null, others: ProjectTypeOut[], editingId: string | null): TypeProblem[] {
  const out: TypeProblem[] = [];
  const name = label.trim();
  const id = idFromLabel(name);
  if (name === "") out.push("nameEmpty");
  else if (id === "") out.push("nameNoLetters");
  else {
    const clash = others.find((o) => o.id !== editingId && (o.id === id || o.label.trim().toLowerCase() === name.toLowerCase()));
    if (clash) out.push(clash.source === "made" ? "nameTaken" : "nameBuiltin");
  }
  if (explainer.trim() === "") out.push("explainerEmpty");
  if (defaultChoice === null) out.push("defaultMissing");
  return out;
}

/** The assignments to send: the default as "*" (none = no key), a kind only when it differs from "same as the default" (""). */
export function mappingOf(defaultChoice: string, perKind: Record<string, string>): Record<string, string> {
  const out: Record<string, string> = {};
  if (defaultChoice !== "") out["*"] = defaultChoice;
  for (const k of KINDS) if ((perKind[k] ?? "") !== "") out[k] = perKind[k];
  return out;
}
