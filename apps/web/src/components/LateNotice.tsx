/* CL-925: ONE notice on every page of an admin while something waits for an agent for longer than 30 minutes (Card variant notice): how many, for whom, since when, when
   that agent last got one, why, and whether the coordinator was told. The server sees it by itself, so it also shows when the postman refuses or its watcher is dead.
   What stands still on purpose is said apart, and alone it is no alarm. It goes away by itself. Primitives only. */
import { useLateDeliveries } from "../api/notices";
import type { ApartRecipient, LateRecipient, LateResponse } from "../api/types";
import { useT } from "../i18n";
import { formatAgo } from "../lib/time";
import { useSession } from "../state/session";
import { Icon } from "./Icon";
import { Card } from "./primitives";

/* Literal keys (no template), so the i18n key check sees each one. */
const WHY: Record<LateRecipient["why"], string> = { watcher_silent: "late.why.watcher", not_picked_up: "late.why.postman", not_arriving: "late.why.noPostman" };
const APART: Record<ApartRecipient["why"], string> = { off: "late.apart.off", paused: "late.apart.paused" };
const TOLD: Record<LateResponse["coordinator"], string> = { told: "late.told", not_told: "late.notTold", nobody: "late.nobody" };
const SHOWN = 5;

export function LateNotice() {
  const { t } = useT();
  const { isAdmin } = useSession(); // the owner and admins act on it; the route answers operators only
  const { data } = useLateDeliveries(isAdmin);
  if (!isAdmin || !data || data.late.length + data.apart.length === 0) return null;
  const { late, apart } = data;
  const alarm = late.length > 0;
  const count = (alarm ? late : apart).reduce((n, l) => n + l.count, 0);
  const why = late[0]?.why; // the same for all: it is about the watcher
  return (
    <div className="needs-login" data-testid="late-deliveries">
      <Card variant="notice" state={alarm ? "attention" : undefined} role={alarm ? "alert" : "status"}>
        <Card.Body>
          <p className="notice-text">
            <span className="notice-title"><Icon name="alert" size="sm" />{t(count === 1 ? "late.title.one" : "late.title.many", { n: count })}</span>
            {why ? <span className="notice-hint">{t(WHY[why])} {t(TOLD[data.coordinator])}</span> : null}
            {late.slice(0, SHOWN).map((l) => (
              <span key={l.agent} className="notice-hint">
                {t("late.agent", { agent: l.agent, n: l.count, since: formatAgo(t, l.since, { kind: "age" }) })}{" "}
                {l.delivered ? t("late.delivered", { age: formatAgo(t, l.delivered, { kind: "age" }) }) : t("late.never")}{l.fieldFull ? ` ${t("late.fieldFull")}` : null}
              </span>
            ))}
            {late.length > SHOWN ? <span className="notice-hint">{t("late.more", { n: late.length - SHOWN })}</span> : null}
            {apart.slice(0, SHOWN).map((l) => <span key={l.agent} className="notice-hint">{t(APART[l.why], { agent: l.agent, n: l.count })}</span>)}
          </p>
        </Card.Body>
      </Card>
    </div>
  );
}
