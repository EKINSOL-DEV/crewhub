/* The rules model of CL-115, shared by the project's Rules card and (later) the ticket's Advanced section: pure functions
   over what `GET /api/projects/{slug}/rules` returns, no React. A draft is a map `{rule key: value}`; a rule is *changed* when
   its draft value differs from the baseline (the default in the project card, the project's value in a ticket). */
import type { RuleGroup, RuleOut, RuleValue } from "../../api/types";

export const GROUPS: readonly RuleGroup[] = ["review", "tests", "gates"];
export type Values = Record<string, RuleValue>;
export const LABEL_RE = /^[a-z0-9][a-z0-9_-]{0,39}$/;

export const sameValue = (a: RuleValue | undefined, b: RuleValue | undefined): boolean =>
  Array.isArray(a) && Array.isArray(b) ? a.length === b.length && a.every((v, i) => v === b[i]) : a === b;

/** A number typed in a field is text until it is sent: compare and send the number ('2' is 2, so retyping an equal value is no change). */
export const normalized = (rule: RuleOut, value: RuleValue | undefined): RuleValue | undefined =>
  rule.type === "int" && typeof value === "string" && /^-?\d+$/.test(value) ? Number(value) : value;

export const valuesOf = (rules: readonly RuleOut[]): Values => Object.fromEntries(rules.map((r) => [r.key, r.value]));
export const defaultsOf = (rules: readonly RuleOut[]): Values => Object.fromEntries(rules.map((r) => [r.key, r.default]));

/** A set value in the order of the rule's options, as the server stores it. */
export const orderedSet = (rule: RuleOut, picked: readonly string[]): string[] => (rule.options ?? []).filter((o) => picked.includes(o));

/** The keys whose draft differs from the baseline, in the rules' order. */
export const changedKeys = (rules: readonly RuleOut[], baseline: Values, draft: Values): string[] =>
  rules.filter((r) => !sameValue(normalized(r, draft[r.key]), normalized(r, baseline[r.key]))).map((r) => r.key);

/** Null when the draft value is one the server accepts; else the kind of problem (a key into `rules.problem.*`). */
export function problemOf(rule: RuleOut, value: RuleValue | undefined): "int" | "label" | null {
  if (rule.type === "int") {
    const n = typeof value === "number" ? value : typeof value === "string" && /^-?\d+$/.test(value) ? Number(value) : NaN;
    return Number.isInteger(n) && n >= (rule.minimum ?? 0) && n <= (rule.maximum ?? 0) ? null : "int";
  }
  if (rule.type === "str") return typeof value === "string" && LABEL_RE.test(value) ? null : "label";
  return null;
}

/** The value as the request sends it: a number typed in a field arrives as text. */
export const wireValue = (rule: RuleOut, value: RuleValue): RuleValue => (rule.type === "int" && typeof value === "string" ? Number(value) : value);

export const draftProblems = (rules: readonly RuleOut[], draft: Values): Record<string, "int" | "label"> => {
  const out: Record<string, "int" | "label"> = {};
  for (const r of rules) {
    const p = problemOf(r, draft[r.key]);
    if (p) out[r.key] = p;
  }
  return out;
};
