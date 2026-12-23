/* CL-859: ONE notice on every page of an admin while the watchdog's nudges wait for their package (Card variant notice, state attention). Nobody is woken then and work can stand
   still without anybody noticing, so it is said loudly and not only in Settings. It goes away by itself. Primitives only. */
import { usePlugins } from "../api/plugins";
import { useT } from "../i18n";
import { useSession } from "../state/session";
import { Icon } from "./Icon";
import { Card } from "./primitives";

function Waiting() {
  const { t } = useT();
  const waits = usePlugins().data?.builtins.some((b) => b.id === "watchdog-nudge" && b.waits);
  if (!waits) return null;
  return (
    <div className="needs-login" data-testid="nudges-wait">
      <Card variant="notice" state="attention" role="alert">
        <Card.Body>
          <p className="notice-text">
            <span className="notice-title"><Icon name="alert" size="sm" />{t("nudges.wait.title")}</span>
            <span className="notice-hint">{t("nudges.wait.why")}</span>
            <span className="notice-hint">{t("nudges.wait.todo")}</span>
          </p>
        </Card.Body>
      </Card>
    </div>
  );
}

export function NudgesNotice() {
  return useSession().isAdmin ? <Waiting /> : null; // only an admin can repair it
}
