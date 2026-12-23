/* The New project wizard's rules (CL-79a), pure: what the form accepts and how a refusal of the server is read. The server owns every
   rule (it answers 400/409); these only say the same thing next to the field before the request, and name what a refusal was about. */
import { ApiError, faultOf } from "../../../api/client";
import { startRefusal } from "../../../api/desktopAssistant";
import { rootProblem } from "./folders";
import { branchOk, splitPasted } from "./repoRules";

export const SLUG_RE = /^[a-z0-9][a-z0-9-]{0,63}$/;
/** The URL `/settings/projects/new` is the wizard, so a project slug "new" would be unreachable there; the server does not reserve it. */
export const WEB_RESERVED_SLUGS = ["new"];

export type Step = 1 | 2 | 3;
export type KeyProblem = "required" | "invalid" | "reserved" | "taken";
export type SlugProblem = "bad" | "reserved";

/** "Shop Web!" → "shop-web": lower case, runs of anything else become one dash, no dash at the ends, at most 64 characters. */
export function slugFromName(name: string): string {
  return name
    .normalize("NFKD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 64)
    .replace(/-+$/g, "");
}

export function slugProblem(slug: string): SlugProblem | null {
  if (!SLUG_RE.test(slug)) return "bad";
  return WEB_RESERVED_SLUGS.includes(slug) ? "reserved" : null;
}

/** The key check's answer (or its absence while empty) as a problem. */
export function keyProblem(key: string, check: { valid: boolean; reserved: boolean; taken: boolean } | undefined): KeyProblem | null {
  if (key === "") return "required";
  if (!check) return null;
  if (!check.valid) return "invalid";
  if (check.reserved) return "reserved";
  return check.taken ? "taken" : null;
}

/** CL-500: "Start from": an empty project (the default) or a GitHub repo the lead's first start clones into the root folder. */
export type StartKind = "empty" | "repo";
export type StartRepoProblem = "required" | "bad";

/** `owner/repo` as typed (a pasted github.com address too) to its normal form; null when it does not pass the repo rules. The CLI repeats the rules, and so does the server: a name that starts with `-` would be an option on the
    command line, so it is refused here too. */
export function startRepoOf(text: string): string | null {
  const parts = splitPasted(text);
  return parts && !parts.name.startsWith("-") ? `${parts.owner}/${parts.name}` : null;
}
export function startRepoProblem(text: string): StartRepoProblem | null {
  return text.trim() === "" ? "required" : startRepoOf(text) === null ? "bad" : null;
}
/** An empty branch is fine (the repo's default). */
export const startBranchBad = (branch: string): boolean => branch.trim() !== "" && !branchOk(branch.trim());

export interface StepOneValues { name: string; key: string; slug: string; root: string; from?: StartKind; repo?: string; branch?: string }
export interface StepOneProblems { name: boolean; key: KeyProblem | null; slug: SlugProblem | null; root: boolean; rootRequired: boolean; repo: StartRepoProblem | null; branch: boolean }

export function stepOneProblems(v: StepOneValues, check: Parameters<typeof keyProblem>[1]): StepOneProblems {
  const fromRepo = v.from === "repo";
  return {
    name: v.name.trim() === "",
    key: keyProblem(v.key, check),
    slug: slugProblem(v.slug),
    root: rootProblem(v.root.trim()) !== null,
    rootRequired: fromRepo && v.root.trim() === "", // the repo is cloned into the root folder: without one there is nowhere to clone
    repo: fromRepo ? startRepoProblem(v.repo ?? "") : null,
    branch: fromRepo && startBranchBad(v.branch ?? ""),
  };
}

export const stepOneOk = (p: StepOneProblems) => !p.name && p.key === null && p.slug === null && !p.root && !p.rootRequired && p.repo === null && !p.branch;

/** What a refused create was about: the step to go back to and the message key. `other` is anything else (try again). */
export type CreateFailure = { kind: "key" | "slug" | "reserved" | "lead" | "keyBad" | "slugBad" | "root" | "projectName" | "startRepo" | "startBranch" | "rate" | "forbidden" | "fault_nothing_saved" | "fault_maybe_saved" | "other" } | { kind: "effort"; sentence: string }; // `effort`: the server refused the lead's effort and its own sentence says which are offered (CL-665)

/** The place a 400 or 409 names, as a path without `body`: the domain's `{field}` is one name, a request-schema (Pydantic) refusal is a list of
    `{loc: ["body", "rootFolder"]}`; the first problem counts. */
function placeOf(detail: unknown): string[] {
  if (Array.isArray(detail)) {
    const loc = (detail[0] as { loc?: unknown } | undefined)?.loc;
    return Array.isArray(loc) ? loc.filter((p): p is string => typeof p === "string").filter((p, i) => !(i === 0 && p === "body")) : [];
  }
  const field = typeof detail === "object" && detail !== null ? (detail as { field?: unknown }).field : undefined;
  return typeof field === "string" ? [field] : [];
}

export function createFailure(error: unknown): CreateFailure {
  if (!(error instanceof ApiError)) return { kind: "fault_maybe_saved" };
  const field = placeOf(error.detail)[0];
  const refusal = startRefusal(error);
  if ("sentence" in refusal) return { kind: "effort", sentence: refusal.sentence };
  const code: string = error.code; // some of the server's codes are not in the web union
  if (code === "key_reserved") return { kind: "reserved" };
  if (code === "exists" && field === "key") return { kind: "key" };
  if (code === "exists" && field === "slug") return { kind: "slug" };
  if (code === "validation_error") {
    if (field === "leadId") return { kind: "lead" };
    if (field === "key") return { kind: "keyBad" };
    if (field === "slug") return { kind: "slugBad" };
    if (field === "rootFolder") return { kind: "root" };
    if (field === "startFrom" || field?.startsWith("startFrom.")) return field === "startFrom.branch" || placeOf(error.detail)[1] === "branch" ? { kind: "startBranch" } : { kind: "startRepo" }; // the domain says "startFrom.branch", a request-schema refusal ["startFrom", "branch"]
    if (field === "name") return { kind: "projectName" };
  }
  if (error.status === 429) return { kind: "rate" };
  if (code === "forbidden" || code === "human_only") return { kind: "forbidden" };
  return { kind: faultOf(error) ?? "other" };
}

/** CL-341: the frame's Continue of the New project wizard is the primary button except on the lead step before a lead is chosen: there "Create the lead" is the one primary action. */
export function continueIsPrimary(phase: 1 | 2 | 3, leadChosen: boolean): boolean {
  return phase !== 2 || leadChosen;
}
