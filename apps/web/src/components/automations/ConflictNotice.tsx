/* CL-686 step 9: the notice the Automations and the Scheduled lists show when a write of theirs answered "someone else changed this" (409), on the desktop and on the phone: what happened to the
   person's edit, and ONE button that closes the notice. One piece used four times (before, two pages and two layouts each wrote their own words and their own layout). The words are the pair of
   keys `ruleList.conflict` / `ruleList.conflict.dismiss`; the layout is `.rule-conflict` (rule-list.css on the desktop, rule-list-phone.css on the phone). The page keeps its own `data-testid`. */
import { useT } from "../../i18n";
import { Button } from "../primitives";

export function ConflictNotice({ testId, onDismiss }: Readonly<{ testId: string; onDismiss: () => void }>) {
  const { t } = useT();
  return (
    <p className="rule-conflict" role="alert" data-testid={testId}>
      {t("ruleList.conflict")}
      <Button size="sm" onClick={onDismiss}>{t("ruleList.conflict.dismiss")}</Button>
    </p>
  );
}
