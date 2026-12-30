/* CL-958: every request of every agent that waits for the owner's click, and every one that is confirmed and not used yet, on the page "Waiting on you".
   The cards are the ones of the chat, with their own checks and calls; this list adds only a line above each: which project, since when, until when, and the way to its chat.
   Only the owner sees it: the server answers nobody else, and the page does not ask for anybody else. */
import { useDockAgents } from "../../api/agents";
import { chatCanOpen, liveLeadOf, pendingRefusal, useBubblesFeature, useConfirmedRequests, usePendingRequests } from "../../api/dm";
import type { PendingRequest } from "../../api/types";
import { useT } from "../../i18n";
import { formatFuture, formatMomentSentence } from "../../lib/time";
import { useSession } from "../../state/session";
import { ConfirmedRequests } from "../bubbles/ConfirmedRequests";
import { openChat } from "../bubbles/queries";
import { PendingRefusal, RequestCard } from "../bubbles/RequestCard";
import { LoadError } from "../LoadError";
import { Button } from "../primitives";
import "../bubbles/bubbles.css";
import "./waiting.css";

export function OwnerRequests() {
  const { isOwner } = useSession();
  return isOwner ? <Requests /> : null;
}

function Requests() {
  const { t, lang } = useT();
  const waiting = usePendingRequests(true);
  const confirmed = useConfirmedRequests();
  const feature = useBubblesFeature(true);
  const agents = useDockAgents(true);
  const about = (r: PendingRequest, more: string) => (
    <div className="request-about">
      <span>{r.project ? t("requestList.project", { project: r.project }) : t("requestList.noProject")}</span>
      {r.messageAt ? <span>{t("requestList.message", { time: formatMomentSentence(t, r.messageAt, { lang }) })}</span> : null}
      <span>{more}</span>
      {chatCanOpen(true, feature.data, liveLeadOf(agents.data?.agents, r.agent)) ? (
        <Button size="sm" variant="link" aria-label={t("requestList.chatOf", { agent: r.agent, target: r.target })} onClick={() => openChat(r.agent, r.id)}>{t("requestList.chat")}</Button>
      ) : null}
    </div>
  );
  /* The one whose time is over first stands first, as in the chat. */
  const open = [...(waiting.data ?? [])].sort((a, b) => Date.parse(a.expiresAt) - Date.parse(b.expiresAt));
  const used = confirmed.data ?? [];
  return (
    <section className="owner-requests" aria-labelledby="owner-requests" data-testid="owner-requests">
      <h2 className="section-title" id="owner-requests">{t("requestList.title")}</h2>
      {waiting.isPending ? <p role="status">{t("common.loading")}</p> : null}
      {pendingRefusal(waiting.error) ? <PendingRefusal error={waiting.error} /> : <LoadError query={waiting} what={t("requestList.loadError")} />}
      {waiting.isSuccess && open.length + used.length === 0 ? <p className="hint" role="status">{t("requestList.empty")}</p> : null}
      {open.length > 0 ? <h3>{t("requestList.waiting")}</h3> : null}
      {open.map((r) => <div key={r.id}>{about(r, t("requestList.until", { time: formatFuture(t, r.expiresAt, { lang, sentence: true }) }))}<RequestCard request={r} /></div>)}
      {used.length > 0 ? <h3>{t("requestList.confirmed")}</h3> : null}
      <ConfirmedRequests requests={used} above={(r) => about(r, t("requestList.confirmedAt", { time: formatMomentSentence(t, r.confirmedAt, { lang }) }))} />
    </section>
  );
}
