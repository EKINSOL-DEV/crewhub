/* CL-416: ONE notice above every page while the postman is not running (Card variant notice, state attention), with why and the one road that fixes it:
   `crewhub setup` (it starts the postman again), or in the desktop app the existing "Start my assistant" step. No button of its own and no new authority:
   the owner uses the road that already exists. Nothing is said while the state is `running` or `unknown`: `unknown` is what the SERVER answers on a fresh install (no watcher has reported) and
   while setup is pending (CL-506). An admin can also choose to skip an assistant during setup (CL-822). */
import { usePostman } from "../api/notices";
import { useOnboarding } from "../api/onboarding";
import type { PostmanState } from "../api/types";
import { useT } from "../i18n";
import { useSession } from "../state/session";
import { Icon } from "./Icon";
import { Button, Card } from "./primitives";
import { useAuthed } from "../api/session";

/* Literal keys (no template), so the i18n key check sees each one. */
const WHY = {
  no_lane: "postman.why.no_lane",
  needs_login: "postman.why.needs_login",
  watcher_silent: "postman.why.watcher_silent",
  limited: "postman.why.limited",
  gone: "postman.why.gone",
} as const;

/** The states a start (setup) helps: there is no lane, no pane, or no one reporting. A login or a limit is not fixed by a start. */
const STARTABLE: ReadonlySet<PostmanState> = new Set(["no_lane", "gone", "watcher_silent"]);
export const isDown = (state: PostmanState | undefined): state is Exclude<PostmanState, "running" | "unknown"> => state !== undefined && state !== "running" && state !== "unknown";

export function PostmanNotice() {
  const { t } = useT();
  const { isAdmin, isOwner, isDesktop } = useSession();
  const { data } = usePostman(useAuthed());
  const checkSetup = isAdmin && data?.state === "no_lane";
  const setup = useOnboarding(checkSetup);
  if (!isDown(data?.state)) return null;
  if (checkSetup && setup.isLoading) return null;
  const lead = checkSetup && !setup.isError ? setup.data?.steps.find((s) => s.step === "lead") : undefined;
  // Keep the delivery status visible without treating an explicitly skipped setup as a service failure.
  if (lead?.state === "skipped" && lead.facts.missing.some((code) => code === "no_inbox_lead" || code === "lead_not_started"))
    return (
      <div className="needs-login" data-testid="postman-notice" data-state={data.state}>
        <Card variant="notice" role="status">
          <Card.Body>
            <p className="notice-text">{t("postman.setup.skipped")}</p>
            {isOwner ? <div className="notice-actions"><Button size="sm" to="/onboarding?step=lead">{t("postman.setup.resume")}</Button></div> : null}
          </Card.Body>
        </Card>
      </div>
    );
  const state = data.state;
  return (
    <div className="needs-login" data-testid="postman-notice" data-state={state}>
      <Card variant="notice" state="attention" role="alert">
        <Card.Body>
          <p className="notice-text">
            <span className="notice-title"><Icon name="alert" size="sm" />{t("postman.title")}</span>
            <span className="notice-hint">{t(WHY[state])}</span>
            {STARTABLE.has(state) ? <span className="notice-hint">{isOwner ? t(isDesktop ? "postman.todo.desktop" : "postman.todo.cli") : t("postman.todo.owner")}</span> : null}
          </p>
          {STARTABLE.has(state) && isOwner && isDesktop ? <div className="notice-actions"><Button size="sm" variant="primary" to="/onboarding?step=lead">{t("postman.todo.go")}</Button></div> : null}
        </Card.Body>
      </Card>
    </div>
  );
}
