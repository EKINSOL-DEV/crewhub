/* CL-487: what an automation can never do (the server's NEVER_DO list, word for word) behind one closed disclosure: a person building a rule does not need it open. */
import { Card } from "../../primitives";
import { useT } from "../../../i18n";

export function NeverDisclosure({ neverDo }: { neverDo: readonly string[] }) {
  const { t } = useT();
  return (
    <Card variant="accordion" data-testid="builder-never">
      <Card.Summary title={t("automations.builder.never.title")} />
      <Card.Body><p className="subtle">{t("automations.builder.never", { list: neverDo.join(", ") })}</p></Card.Body>
    </Card>
  );
}
