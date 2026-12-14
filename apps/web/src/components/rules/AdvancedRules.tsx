/* The "Advanced" accordion of the New ticket page (CL-115): the project's rules, each starting at the project's value, so changing
   one overrides it for this ticket only. Collapsed by default, so the normal flow never sees it. A person's tool: the server refuses an
   override from an agent, and the ticket shows afterwards that it runs with overrides. Rendered only when the server has the rules. */
import type { RuleOut } from "../../api/types";
import { useT } from "../../i18n";
import { Card, Chip } from "../primitives";
import { RuleFields } from "./RuleFields";
import type { Values } from "./ruleModel";

export function AdvancedRules({ rules, values, projectValues, onChange, count, open, onOpenChange }: { rules: readonly RuleOut[]; values: Values; projectValues: Values; onChange: (key: string, value: Values[string]) => void; count: number; open: boolean; onOpenChange: (open: boolean) => void }) {
  const { t } = useT();
  return (
    <Card variant="accordion" open={open} onToggle={(e) => onOpenChange((e.currentTarget as unknown as HTMLDetailsElement).open)} data-testid="advanced-rules">
      <Card.Summary title={t("rules.advanced")}>
        {count > 0 ? <Chip data-testid="advanced-count">{t("rules.advanced.count", { count })}</Chip> : null}
      </Card.Summary>
      <Card.Body className="rules-body">
        <p className="hint">{t("rules.advanced.help")}</p>
        <RuleFields rules={rules} values={values} baseline={projectValues} onChange={onChange} baselineName={t("rules.project")} changedText={t("rules.overridden")} idPrefix="adv" groupLevel={2} />
      </Card.Body>
    </Card>
  );
}
