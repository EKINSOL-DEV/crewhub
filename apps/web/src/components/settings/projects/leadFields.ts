/* CL-291 (leadFields.ts): the New project wizard's "make a lead" block, as pure words and checks (no state): the fields, how each is checked (the same rules the
   CLI and the server apply: the page only says it early), the ONE line for the assistant and the ONE command for the owner's own terminal. */
import type { ToolsResponse } from "../../../api/toolsTypes";
import { AGENT_NAME, type ModelOut } from "../../../api/types";
import { rowState } from "../../tools/toolsModel";
import { thisComputer } from "../../tools/computersModel";
import { folderOk, outsideHome } from "./folders";
import type { Where } from "../../placement/placement";

export const MODEL_ID = /^[A-Za-z0-9][A-Za-z0-9._/:[\]-]{0,79}$/;
export const PROGRAMS = ["claude", "codex", "opencode"] as const;
export type Program = (typeof PROGRAMS)[number];
/** The value of the "other..." model option (it cannot be a model id: it starts with an underscore). */
export const OTHER_MODEL = "_other";
const DEFAULT_EFFORTS = ["low", "medium", "high", "xhigh", "max"];

/** The slug cut to 32 characters (what the name rule allows), as the default name of the new lead. */
export const defaultName = (slug: string) => slug.slice(0, 32).replace(/-+$/, "");

export type NameProblem = "bad" | "taken";
/** `existing`: the agent ids the page knew when the block opened (a name that is one of them is taken). */
export function nameProblem(name: string, existing: ReadonlySet<string>): NameProblem | null {
  if (!AGENT_NAME.test(name)) return "bad";
  return existing.has(name) ? "taken" : null;
}

/** The programs this computer's report says are installed AND signed in, in the page's order (CL-768: one computer, `thisComputer`);
    `null` when its report says nothing about them. */
export function readyPrograms(tools: ToolsResponse | undefined): Program[] | null {
  const here = thisComputer(tools).host;
  const rows = here === null || here.disabled ? [] : here.tools;
  if (rows.length === 0) return null;
  return PROGRAMS.filter((p) => rows.some((r) => r.tool === p && rowState(r.installed, r.auth) === "ok"));
}

export const modelsOf = (models: ModelOut[] | null, kind: string) => (models ?? []).filter((m) => m.kind === kind);

/** Whether the program takes an effort at all: opencode does not (its `effortsOf` is `null` by its kind, whatever the models list says). */
export const takesEffort = (kind: string) => kind !== "opencode";

/** The efforts to offer: the chosen model's own; for "other..." or an unknown model every effort the program's models name, else a plain list. `null` = none (opencode). */
export function effortsOf(models: ModelOut[] | null, kind: string, model: string): string[] | null {
  if (!takesEffort(kind)) return null;
  const own = modelsOf(models, kind).find((m) => m.model === model)?.efforts;
  if (own) return own.length > 0 ? own : null; // the list says the program takes none
  const union = [...new Set(modelsOf(models, kind).flatMap((m) => m.efforts))];
  return union.length > 0 ? union : DEFAULT_EFFORTS;
}

/** CL-968: what the program's list says about this model id. `case` = the list holds it, but written with other capitals; `noList` = there is no list to look in. `null` = nothing to say: it is
    listed, no usable id yet, or the list is still being read. It never refuses: the list is a help, and a new model can exist before it does. */
export type ModelRemark = { why: "case"; known: string } | { why: "unlisted" } | { why: "noList" };
export function modelRemark(models: ModelOut[] | null, failed: boolean, kind: string, model: string): ModelRemark | null {
  if (kind === "" || !MODEL_ID.test(model)) return null;
  if (models === null && !failed) return null;
  const mine = modelsOf(models, kind);
  if (mine.length === 0) return { why: "noList" };
  if (listHas(mine, model)) return null;
  const known = mine.find((m) => m.model.toLowerCase() === model.toLowerCase())?.model ?? (listHas(mine, model.toLowerCase()) ? model.toLowerCase() : undefined);
  return known ? { why: "case", known } : { why: "unlisted" };
}
/** The list names Claude's models by their family (`opus`); a full name of a listed family (`claude-opus-5-6`) is known too, and either with `[1m]` behind it. `model_remark` in clients/crewhub.py
    does the same: `modelRemark.cases.json` holds both to one table. */
const CLAUDE_FULL = /^claude-(?:\d+-)*([a-z]+)(?:-\d+)+$/;
function listHas(mine: ModelOut[], model: string): boolean {
  const claude = mine[0].kind === "claude", plain = claude ? model.replace(/\[1m\]$/, "") : model;
  const family = claude ? CLAUDE_FULL.exec(plain)?.[1] : undefined;
  return mine.some((m) => m.model === model || m.model === plain || m.model === family);
}

export type FolderProblem = "bad" | "outside";
export const folderProblem = (folder: string, home: string | null | undefined): FolderProblem | null =>
  folder === "" ? null : !folderOk(folder) ? "bad" : outsideHome(folder, home) ? "outside" : null;

export interface LeadFields {
  name: string;
  kind: Program | "";
  model: string;
  effort: string; // "" = none
  folder: string;
  session: string; // "" = none named
  where: Where;
  /** CL-605: a role's key while the form still holds that role's own model and effort: the line and the command then name the role, not the model and effort (the lead's
      `crewhub lead new --role` reads them from the server). */
  role?: string;
}

const PLAIN = /^[A-Za-z0-9._/@+-]+$/;
const quote = (v: string) => (PLAIN.test(v) ? v : `'${v.replace(/'/g, `'\\''`)}'`);

/** `crewhub lead new <name> --kind K (--role R | --model M [--effort E]) --cwd F [--session S] [--where tab|space]` (split is the CLI's default: no flag). */
export function leadNewFullCommand(f: LeadFields): string {
  return [
    `crewhub lead new ${f.name}`,
    f.kind ? `--kind ${f.kind}` : "",
    f.role ? `--role ${f.role}` : "",
    !f.role && f.model ? `--model ${quote(f.model)}` : "",
    !f.role && f.effort ? `--effort ${f.effort}` : "",
    f.folder ? `--cwd ${quote(f.folder)}` : "",
    f.session ? `--session ${quote(f.session)}` : "",
    f.where !== "split" ? `--where ${f.where}` : "",
  ].filter(Boolean).join(" ");
}

/** The ONE line for the assistant, from phrases (`t`) so every word is i18n: "Create the lead cpl: claude, model opus, effort medium, folder /x, in the herdr session default, in a new space." */
export function leadLine(t: (key: string, vars?: Record<string, string | number>) => string, f: LeadFields): string {
  const parts = [
    f.kind || "",
    f.role ? t("newlead.line.role", { role: f.role }) : "",
    !f.role && f.model ? t("newlead.line.model", { model: f.model }) : "",
    !f.role && f.effort ? t("newlead.line.effort", { effort: f.effort }) : "",
    f.folder ? t("newlead.line.folder", { folder: f.folder }) : "",
    f.session ? t("placement.line.sessionPart", { session: f.session }) : "",
    f.where === "split" ? "" : t(`placement.line.${f.where}Part`),
  ].filter(Boolean);
  return t("newlead.line.base", { name: f.name, rest: parts.length > 0 ? `: ${parts.join(", ")}` : "" });
}
