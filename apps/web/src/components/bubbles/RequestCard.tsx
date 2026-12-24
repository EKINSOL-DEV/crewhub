import { useId, useLayoutEffect, useRef, useState } from "react";
import { ApiError } from "../../api/client";
import type { PendingRequest } from "../../api/types";
import { useT } from "../../i18n";
import { Button, Card } from "../primitives";
import { pendingRefusal, useDecideRequest, useDecidingRequests } from "../../api/dm";
import { useReadToEnd } from "./useReadToEnd";
import { whoAsks } from "./whoAsks";

/* CL-240: a bound request waits for the owner's CLICK. The card says who asks (the lead by its fixed name, "acting for you"), what and on whom in plain words, and has two Buttons.
   Nothing is read out of the owner's message to decide anything: the lead's command is confirmed by this click and by nothing else. After Confirm the lead retries
   its same command. It is the kit's `card-notice` in its `request` state (the same family as the agent-action confirmation), in the thread next to the message.
   CL-281: the SAME card is also pinned above the message field while a request waits (`pinned`: the modifier class `request-card-pinned`, the same words, buttons and calls),
   so the owner does not have to scroll to it; a click on either card decides the request and both leave together (the pending list is refetched). */
const ACTIONS: Record<string, string> = {
  "agents.create": "agents.request.action.create",
  "agents.patch": "agents.request.action.patch",
  "rights.grant": "agents.request.action.grantRights",
  "rights.revoke": "agents.request.action.revokeRights",
  "membership.set": "agents.request.action.membership",
  "projects.archive": "agents.request.action.archiveProject",
  "features.set": "agents.request.action.setFeature",
  "repos.patch": "agents.request.action.changeRepo",
  "repos.target": "agents.request.action.chooseRepo",
  "rights.list": "agents.request.action.list",
  "projects.create": "agents.request.action.createProject",
  "projects.patch": "agents.request.action.changeProject",
  "projects.restore": "agents.request.action.restoreProject",
  "labels.create": "agents.request.action.createLabel",
  "labels.patch": "agents.request.action.changeLabel",
  "labels.delete": "agents.request.action.deleteLabel",
  "milestones.create": "agents.request.action.createMilestone",
  "milestones.patch": "agents.request.action.changeMilestone",
  "milestones.move": "agents.request.action.moveMilestone",
  "milestones.archive": "agents.request.action.archiveMilestone",
  "milestones.restore": "agents.request.action.restoreMilestone",
  "repos.create": "agents.request.action.createRepo",
  "repos.retire": "agents.request.action.retireRepo",
  "repos.unretire": "agents.request.action.unretireRepo",
};

// CL-947: the server refuses a confirm of these; the card says why, and only Decline is left.
const ONLY_DECLINE = { no_lines: "agents.request.noLines", unclear: "agents.request.unclear", changed: "agents.request.changed" } as const;

/* CL-949: a text that somebody chose stands on its own line, cut short by the server. What was cut opens in its place, as plain text. */
function Said({ fact, open, onToggle }: { fact: NonNullable<PendingRequest["facts"]>[number]; open: boolean; onToggle: () => void }) {
  const { t } = useT();
  if (!fact.full) return fact.value;
  return (
    <>
      <span className={open ? "request-whole" : undefined}>{open ? fact.full : fact.value}</span>{" "}
      <Button size="sm" variant="link" expanded={open} aria-label={`${t(open ? "agents.request.less" : "agents.request.whole")}: ${fact.name}`} onClick={onToggle}>{t(open ? "agents.request.less" : "agents.request.whole")}</Button>
    </>
  );
}

/** What is asked, on what, and the lines of what will change. */
export function RequestLines({ request, isOpen, onToggle }: { request: Pick<PendingRequest, "action" | "target" | "facts">; isOpen: (name: string) => boolean; onToggle: (name: string) => void }) {
  const { t } = useT();
  const key = ACTIONS[request.action];
  return (
    <dl className="notice-facts">
      <div><dt>{t("agents.request.what")}</dt><dd>{key ? t(key) : t("agents.request.actionOther")}</dd></div>
      <div><dt>{t("agents.request.on")}</dt><dd>{request.target}</dd></div>
      {(request.facts ?? []).map((fact) => (
        <div key={fact.name} className="request-line" data-fact={fact.name}><dt>{fact.name}</dt><dd><Said fact={fact} open={isOpen(fact.name)} onToggle={() => onToggle(fact.name)} /></dd></div>
      ))}
    </dl>
  );
}

export function RequestCard({ request, pinned = false }: { request: PendingRequest; pinned?: boolean }) {
  const { t } = useT();
  const decide = useDecideRequest();
  const title = useId();
  const failed = decide.error instanceof ApiError ? decide.error.code : decide.isError ? "error" : null;
  const deciding = useDecidingRequests();
  const busy = decide.isPending || decide.isSuccess || deciding.includes(request.id);
  /* CL-949: the last line first. The sentence keeps its place once it stood there, so no button moves under a finger; the focus stays in the card. */
  const facts = request.facts ?? [];
  const reading = useReadToEnd(request.id, JSON.stringify([request.id, request.action, request.target, facts]), facts, pinned);
  const waits = !reading.read && !request.onlyDecline;
  const sentence = useRef<HTMLSpanElement>(null);
  const { card } = reading;
  const [asked, setAsked] = useState(false); /* the sentence was used: then its end is said too */
  /* Read with the sentence: the two buttons come into view, also where they stand at the end of the card. */
  useLayoutEffect(() => { if (asked && !waits) reading.actions.current?.scrollIntoView?.({ block: "nearest" }); }, [asked, waits, reading.actions]);
  useLayoutEffect(() => {
    if (!waits && sentence.current?.contains(document.activeElement)) card.current?.focus({ preventScroll: true });
  }, [waits, card]);
  return (
    <Card as="section" variant="notice" data-state="request" className={pinned ? "request-card request-card-pinned" : "request-card"} aria-labelledby={title} data-testid="request-card" data-pinned={pinned ? "" : undefined}>
      <Card.Body compact={pinned}>
        <div className="notice-text" ref={card} tabIndex={-1} data-request={request.id}>
          <p className="notice-title" id={title}><span>{t("agents.request.title", { who: whoAsks(t, request.agent, request.agentName) })}</span></p>
          <RequestLines request={request} isOpen={reading.isOpen} onToggle={reading.toggle} />
          {/* CL-949: the server makes no request without lines any more; one of an older version can still wait */}
          {!request.facts?.length && !request.onlyDecline ? <p>{t("agents.request.noLines")}</p> : null}
          {request.onlyDecline ? <p role="status">{t(ONLY_DECLINE[request.onlyDecline])}</p> : <p className="hint">{t("agents.request.after", { lead: request.agent })}</p>}
          <span ref={reading.end} aria-hidden="true" />
        </div>
        <div className="notice-actions" data-loose={reading.loose ? "" : undefined} ref={reading.actions}>
          <Button size="sm" variant="primary" disabled={busy || !reading.ready || !!request.onlyDecline} onClick={() => { if (reading.begunHere()) decide.mutate({ id: request.id, decision: "confirm" }); }}>{t("agents.request.confirm")}</Button>
          <Button size="sm" disabled={busy} onClick={() => decide.mutate({ id: request.id, decision: "decline" })}>{t("agents.request.decline")}</Button>
          {reading.waited && !request.onlyDecline ? <span ref={sentence} className="request-read" data-done={waits ? undefined : ""}><Button size="sm" variant="link" onClick={() => { setAsked(true); reading.further(); }}>{t(reading.off ? "agents.request.tooLarge" : "agents.request.readFirst")}</Button></span> : null}
          <span className="sr-only" role="status">{(asked || pinned) && reading.waited && reading.ready && !request.onlyDecline ? t("agents.request.readDone") : ""}</span>
        </div>
        {/* The list says "changed" itself after a refresh; until then, or when that fails, the click is answered here. */}
        {failed && !(failed === "request_outdated" && request.onlyDecline) ? <p className="hint" role="alert">{failed === "request_outdated" ? t("error.request_outdated") : t("agents.request.failed", { code: failed })}</p> : null}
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
