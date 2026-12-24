import { Fragment, useEffect, useRef, useState, type ReactNode } from "react";
import { useWithdrawRequest, type WithdrawOutcome } from "../../api/dm";
import type { ConfirmedRequest } from "../../api/types";
import { useT } from "../../i18n";
import { formatFuture } from "../../lib/time";
import { Button, Card } from "../primitives";
import { RequestLines } from "./RequestCard";
import { useRest } from "./useReadToEnd";

/* CL-949: what the owner confirmed and the lead has not used yet, at the end of the conversation: until when it can be used, and Withdraw.
   A request whose time is over stays here, with Withdraw, as long as the server lists it. What a withdraw came to stays until the chat closes.
   The lead goes by its fixed name: two can have the same shown name. */
function ConfirmedCard({ request, outcome, onOutcome }: { request: ConfirmedRequest; outcome?: WithdrawOutcome; onOutcome: (outcome: WithdrawOutcome) => void }) {
  const { t, lang } = useT();
  const withdraw = useWithdrawRequest();
  const [open, setOpen] = useState<string[]>([]);
  const rest = useRest(`confirmed ${request.id}`, false);
  const lead = request.agent, title = `confirmed-${request.id}`;
  const over = request.overdue || request.onlyDecline;
  return (
    <Card as="section" variant="notice" className="request-card" aria-labelledby={title} data-testid="confirmed-request">
      <Card.Body>
        <div className="notice-text" tabIndex={-1} data-request={request.id}>
          <p className="notice-title" id={title}><span>{t(outcome ? `agents.request.outcome.${outcome}` : over ? "agents.request.confirmedOver" : "agents.request.confirmed", { lead })}</span></p>
          <RequestLines request={request} isOpen={(name) => open.includes(name)} onToggle={(name) => setOpen(open.includes(name) ? open.filter((n) => n !== name) : [...open, name])} />
          {!outcome && <p className="hint">{over ? t("agents.request.overAfter", { lead }) : t("agents.request.until", { lead, time: formatFuture(t, request.expiresAt, { lang, sentence: true }) })}</p>}
        </div>
        {!outcome && <div className="notice-actions">
          <Button size="sm" disabled={withdraw.isPending || !rest.rested} onClick={() => { if (rest.begunHere()) withdraw.mutate(request.id, { onSuccess: ({ outcome: end }) => onOutcome(end) }); }}>{t("agents.request.withdraw")}</Button>
        </div>}
        {withdraw.isError && !outcome ? <p className="hint" role="alert">{t("agents.request.withdrawFailed", { lead })}</p> : null}
      </Card.Body>
    </Card>
  );
}

/** `above`: what a page says over each card (the list of all requests, CL-958). That page never scrolls by itself: other requests can still wait above. */
export function ConfirmedRequests({ requests, above }: { requests: ConfirmedRequest[]; above?: (request: ConfirmedRequest) => ReactNode }) {
  const { t } = useT();
  const [ended, setEnded] = useState<{ request: ConfirmedRequest; outcome: WithdrawOutcome }[]>([]);
  const outcomeOf = (id: string) => ended.find((e) => e.request.id === id)?.outcome;
  const all = [...requests, ...ended.map((e) => e.request).filter((r) => !requests.some((q) => q.id === r.id))].sort((a, b) => a.confirmedAt.localeCompare(b.confirmedAt));
  const last = ended.at(-1);
  /* One that is confirmed while the chat is open comes into view, so it is seen where it went. */
  const list = above !== undefined, end = useRef<HTMLSpanElement>(null), count = useRef(requests.length);
  useEffect(() => {
    if (!list && requests.length > count.current) end.current?.scrollIntoView?.({ block: "nearest" });
    count.current = requests.length;
  }, [requests.length, list]);
  return <>
    {all.map((r) => <Fragment key={r.id}>{above?.(r)}<ConfirmedCard request={r} outcome={outcomeOf(r.id)} onOutcome={(outcome) => setEnded((before) => [...before, { request: r, outcome }])} /></Fragment>)}
    <span ref={end} aria-hidden="true" />
    <span className="sr-only" role="status">{last ? t(`agents.request.outcome.${last.outcome}`, { lead: last.request.agent }) : ""}</span>
  </>;
}
