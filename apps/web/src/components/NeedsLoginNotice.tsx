/* CL-329: ONE notice on every page while any agent's tool says its login expired (Card variant notice, state attention): which agents, since when,
   and the one thing to do. When they are back, one line says so (how many messages were waiting then) for ten minutes. Primitives only. */
import { useNeedsLogin } from "../api/notices";
import { useSession } from "../state/session";
import { useT } from "../i18n";
import { Card } from "./primitives";
import { Icon } from "./Icon";
import { formatAgo } from "../lib/time";

function names(list: string[]): string {
  return list.length <= 1 ? (list[0] ?? "") : `${list.slice(0, -1).join(", ")} & ${list[list.length - 1]}`;
}

export function NeedsLoginNotice() {
  const { t } = useT();
  const { isAdmin } = useSession(); // the owner and admins act on it; the route answers operators only
  const { data } = useNeedsLogin(isAdmin);
  if (!isAdmin || !data || (data.needsLogin.length === 0 && data.back.length === 0)) return null;
  const waiting = data.needsLogin;
  return (
    <div className="needs-login" data-testid="needs-login">
      {waiting.length > 0 ? (
        <Card variant="notice" state="attention" role="alert" data-testid="needs-login-card">
          <Card.Body>
            <p className="notice-text">
              <span className="notice-title"><Icon name="alert" size="sm" />{t(waiting.length === 1 ? "needsLogin.title.one" : "needsLogin.title.many", { names: names(waiting.map((w) => w.agent)) })}</span>
              <span className="notice-hint">{t("needsLogin.since", { since: waiting.map((w) => `${w.agent}: ${formatAgo(t, w.since, { kind: "age" })}`).join(", ") })}</span>
              <span className="notice-hint">{t("needsLogin.todo", { panes: names(waiting.map((w) => w.agent)) })}</span>
            </p>
          </Card.Body>
        </Card>
      ) : null}
      {data.back.map((b) => (
        <Card key={`${b.agent}-${b.at}`} variant="notice" role="status" data-testid="needs-login-back">
          <Card.Body>
            <p className="notice-text"><span className="notice-hint">{t(b.held === 0 ? "needsLogin.back" : b.held === 1 ? "needsLogin.back.one" : "needsLogin.back.other", { agent: b.agent, held: b.held })}</span></p>
          </Card.Body>
        </Card>
      ))}
    </div>
  );
}
