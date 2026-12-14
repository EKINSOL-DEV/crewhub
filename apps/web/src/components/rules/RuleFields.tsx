/* The rule rows (CL-115): one section per group, one row per rule, built from Field, Chip and Button only. The same component
   serves the project's Rules card (baseline = the defaults) and the ticket's Advanced section (baseline = the project's values):
   a row whose value differs from the baseline shows a "changed" chip and a Reset to the baseline. The rule list comes from the
   server, so a new rule is a registry line, not a UI change. */
import type { RuleGroup, RuleOut, RuleValue } from "../../api/types";
import { useT } from "../../i18n";
import { Button, Chip, Field } from "../primitives";
import { GROUPS, normalized, orderedSet, problemOf, sameValue, type Values } from "./ruleModel";

export interface RuleFieldsProps {
  rules: readonly RuleOut[];
  values: Values;
  baseline: Values;
  onChange: (key: string, value: RuleValue) => void;
  disabled?: boolean;
  /** `changed` chip text and the hint before the baseline ("Default" / "Project rule"). */
  baselineName: string;
  changedText: string;
  idPrefix: string;
  /** The heading level of a group's title: one below the heading of the place that holds the rows (an h1 page: 2, a card under an h2: 3). */
  groupLevel?: 2 | 3 | 4;
}

/** How a rule's value reads in a hint or an option: the i18n label of an enum or set option, on or off, the label text itself. */
export function useValueText() {
  const { t } = useT();
  return (rule: RuleOut, value: RuleValue): string => {
    const one = (v: string) => (rule.type === "enum" || rule.type === "set" ? t(`rules.opt.${v}`) : v);
    if (typeof value === "boolean") return t(value ? "rules.on" : "rules.off");
    if (Array.isArray(value)) return value.length ? value.map(one).join(", ") : t("rules.none");
    return one(String(value));
  };
}

function Row({ rule, p }: { rule: RuleOut; p: RuleFieldsProps }) {
  const { t } = useT();
  const text = useValueText();
  const value = p.values[rule.key] ?? rule.default;
  const base = p.baseline[rule.key] ?? rule.default;
  const changed = !sameValue(normalized(rule, value), normalized(rule, base));
  const problem = problemOf(rule, value);
  const id = `${p.idPrefix}-${rule.key}`;
  const hint = t("rules.baseline", { name: p.baselineName, value: text(rule, base) });
  const error = problem ? t(`rules.problem.${problem}`, { min: rule.minimum ?? 0, max: rule.maximum ?? 0 }) : undefined;
  const set = (v: RuleValue) => p.onChange(rule.key, v);
  let control;
  if (rule.type === "bool") {
    control = <Field control="checkbox" id={id} label={rule.label} checked={value === true} disabled={p.disabled} onChange={(e) => set(e.target.checked)} hint={hint} />;
  } else if (rule.type === "enum") {
    control = (
      <Field control="select" id={id} label={rule.label} value={String(value)} disabled={p.disabled} onChange={(e) => set(e.target.value)} hint={hint}>
        {(rule.options ?? []).map((o) => (
          <option key={o} value={o}>{text(rule, o)}</option>
        ))}
      </Field>
    );
  } else if (rule.type === "int") {
    control = <Field id={id} label={rule.label} type="number" inputMode="numeric" min={rule.minimum ?? undefined} max={rule.maximum ?? undefined} step={1} value={String(value)} disabled={p.disabled} onChange={(e) => set(e.target.value)} hint={hint} error={error} />;
  } else if (rule.type === "str") {
    control = <Field id={id} label={rule.label} value={String(value)} maxLength={40} disabled={p.disabled} onChange={(e) => set(e.target.value)} hint={hint} error={error} />;
  } else {
    const picked = Array.isArray(value) ? value : [];
    control = (
      <fieldset className="rule-set" aria-describedby={`${id}-hint`}>
        <legend className="label">{rule.label}</legend>
        <div className="rule-set-options">
          {(rule.options ?? []).map((o) => (
            <Field key={o} control="checkbox" id={`${id}-${o}`} label={text(rule, o)} checked={picked.includes(o)} disabled={p.disabled} onChange={(e) => set(orderedSet(rule, e.target.checked ? [...picked, o] : picked.filter((x) => x !== o)))} />
          ))}
        </div>
        <div className="hint" id={`${id}-hint`}>{hint}</div>
      </fieldset>
    );
  }
  return (
    <div className="rule-row" data-rule={rule.key} data-changed={changed ? "true" : undefined}>
      <div className="rule-control">{control}</div>
      <div className="rule-state">
        {changed ? <Chip data-testid={`rule-changed-${rule.key}`}>{p.changedText}</Chip> : null}
        {changed && !p.disabled ? (
          <Button size="sm" variant="ghost" onClick={() => set(base)} aria-label={t("rules.reset.for", { label: rule.label })}>{t("rules.reset")}</Button>
        ) : null}
      </div>
    </div>
  );
}

export function RuleFields(p: RuleFieldsProps) {
  const { t } = useT();
  const Heading = `h${p.groupLevel ?? 3}` as "h2" | "h3" | "h4";
  return (
    <>
      {GROUPS.map((g: RuleGroup) => {
        const rules = p.rules.filter((r) => r.group === g);
        if (!rules.length) return null;
        return (
          <section key={g} className="rule-group" aria-labelledby={`${p.idPrefix}-group-${g}`} data-group={g}>
            <Heading className="rule-group-title" id={`${p.idPrefix}-group-${g}`}>{t(`rules.group.${g}`)}</Heading>
            {rules.map((r) => (
              <Row key={r.key} rule={r} p={p} />
            ))}
          </section>
        );
      })}
    </>
  );
}
