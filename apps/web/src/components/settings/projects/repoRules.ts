/* The rules of a repo as the server has them (domain/repos.py, CL-26 T44b), so the add form says what is wrong before it
   asks. The server stays the judge: whatever passes here is checked there again. ASCII only, whole value. */
export const OWNER_MAX = 39;
export const NAME_MAX = 100;
export const BRANCH_MAX = 100; // characters (code points), as the server counts them
/** What a branch input lets in: `maxlength` counts UTF-16 units and a character is two of them at most. The rule decides. */
export const BRANCH_INPUT_MAX = BRANCH_MAX * 2;
export const DEFAULT_BRANCH = "main";

const OWNER = /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$/;
const NAME = /^[A-Za-z0-9._-]{1,100}$/;
const BRANCH_FORBIDDEN = new Set(" ~^:?*[\\");

/** 1-39 letters, digits and hyphens; no hyphen at either end. */
export const ownerOk = (owner: string): boolean => OWNER.test(owner);

/** 1-100 letters, digits, `.`, `_` and `-`; not `.` or `..`. */
export const nameOk = (name: string): boolean => NAME.test(name) && name !== "." && name !== "..";

/** The rules of `git check-ref-format --branch`. A branch may hold any character that is not forbidden, so its length is
    counted in characters like the server does (Python's `len`), not in UTF-16 units: 51 emoji are 51, not 102. */
export function branchOk(branch: string): boolean {
  const length = [...branch].length;
  if (length < 1 || length > BRANCH_MAX || branch === "@") return false;
  if (branch.startsWith(".") || branch.startsWith("-") || branch.endsWith(".") || branch.endsWith("/") || branch.endsWith(".lock")) return false;
  if (branch.includes("..") || branch.includes("//") || branch.includes("@{")) return false;
  for (const c of branch) {
    const code = c.codePointAt(0) ?? 0;
    if (code < 32 || code === 127 || BRANCH_FORBIDDEN.has(c)) return false;
  }
  return branch.split("/").every((part) => part !== "" && !part.startsWith(".") && !part.endsWith(".lock"));
}

/** `owner/name` as people paste it (also from a GitHub address): its two parts when both pass the rules, else null. */
export function splitPasted(text: string): { owner: string; name: string } | null {
  const found = /^(?:https:\/\/github\.com\/)?([^/\s]+)\/([^/\s]+?)(?:\.git)?\/?$/.exec(text.trim());
  if (!found) return null;
  const [, owner = "", name = ""] = found;
  return ownerOk(owner) && nameOk(name) ? { owner, name } : null;
}

/** The address of a repo on GitHub, built here from parts that pass the rules (never taken from a response); null otherwise. */
export const githubUrl = (owner: string, name: string): string | null => (ownerOk(owner) && nameOk(name) ? `https://github.com/${owner}/${name}` : null);
