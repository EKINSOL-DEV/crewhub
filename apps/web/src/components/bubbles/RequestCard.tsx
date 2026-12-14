import { useId } from "react";
import { ApiError } from "../../api/client";
import type { PendingRequest } from "../../api/types";
import { useT } from "../../i18n";
import { Button, Card } from "../primitives";
import { pendingRefusal, useDecideRequest, useDecidingRequests } from "../../api/dm";

/* CL-240: a bound request waits for the owner's CLICK. The card says who asks (the lead, "acting for you"), what and on whom in plain words, and has two Buttons.
   Nothing is read out of the owner's message to decide anything: the lead's command is confirmed by this click and by nothing else. After Confirm the lead retries
   its same command. It is the kit's `card-notice` in its `request` state (the same family as the agent-action confirmation), in the thread next to the message.
   CL-281: the SAME card is also pinned above the message field while a request waits (`pinned`: the modifier class `request-card-pinned`, the same words, buttons and calls),
   so the owner does not have to scroll to it; a click on either card decides the request and both leave together (the pending list is refetched). */
const ACTIONS: Record<string, string> = {
  "agents.create": "agents.request.action.create",
  "agents.patch": "agents.request.action.patch",
  "rights.grant": "agents.request.action.grantRights",
  "rights.revoke": "agents.request.action.revokeRights",
  "projects.archive": "agents.request.action.archiveProject",
  "features.set": "agents.request.action.setFeature",
};

export function RequestCard({ request, pinned = false }: { request: PendingRequest; pinned?: boolean }) {
  const { t } = useT();
  const decide = useDecideRequest();
  const title = useId();
  const key = ACTIONS[request.action];
  const failed = decide.error instanceof ApiError ? decide.error.code : decide.isError ? "error" : null;
  const deciding = useDecidingRequests();
  const busy = decide.isPending || decide.isSuccess || deciding.includes(request.id);
  return (
    <Card as="section" variant="notice" data-state="request" className={pinned ? "request-card request-card-pinned" : "request-card"} aria-labelledby={title} data-testid="request-card" data-pinned={pinned ? "" : undefined}>
      <Card.Body compact={pinned}>
        <div className="notice-text">
          <p className="notice-title" id={title}><span>{t("agents.request.title", { lead: request.agentName })}</span></p>
          <dl className="notice-facts">
            <div><dt>{t("agents.request.what")}</dt><dd>{key ? t(key) : t("agents.request.actionOther", { action: request.action })}</dd></div>
            <div><dt>{t("agents.request.on")}</dt><dd>{request.target}</dd></div>
            {(request.facts ?? []).map((fact) => (
              <div key={fact.name}><dt>{fact.name}</dt><dd>{fact.value}</dd></div>
            ))}
          </dl>
          <p className="hint">{t("agents.request.after", { lead: request.agentName })}</p>
        </div>
        <div className="notice-actions">
          <Button size="sm" variant="primary" disabled={busy} onClick={() => decide.mutate({ id: request.id, decision: "confirm" })}>{t("agents.request.confirm")}</Button>
          <Button size="sm" disabled={busy} onClick={() => decide.mutate({ id: request.id, decision: "decline" })}>{t("agents.request.decline")}</Button>
        </div>
        {failed ? <p className="hint" role="alert">{t("agents.request.failed", { code: failed })}</p> : null}
      </Card.Body>
    </Card>
  );
}

/* CL-351: the pending list was REFUSED (not empty): one plain sentence in the place the card would stand, never nothing. */
export function PendingRefusal({ error }: { error: unknown }) {
  const { t } = useT();
  const refusal = pendingRefusal(error);
  if (!refusal) return null;
  return <p className="hint" role="status" data-testid="requests-refused">{t(refusal.key, { reason: refusal.reason ? t(refusal.reason) : "" })}</p>;
}
