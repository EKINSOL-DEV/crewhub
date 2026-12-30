/* CL-291: the hand-off of the "make a lead" block, the one piece that says HOW the line reaches the assistant (a small piece on purpose: it can be swapped for another way).
   The button SENDS the line shown right above it as the owner's own chat message (the same POST as the message field, no route of its own). The step then shows what happens,
   derived from the lists the app already has (nothing is kept twice):
     sent, nothing yet      -> a spinner "your assistant is making the lead"
     a request names our message -> the SAME RequestCard from the SAME pending list (Confirm / Decline are the same calls)
     the card is gone       -> a spinner until the lead appears (the block selects it)
     a reply from the assistant instead -> its newest words and a Button that opens the chat (a question or a refusal)
     nothing for 60 s       -> says the assistant does not react and offers the terminal command
   The button is busy from the click until an outcome: a second click cannot send a second message. The owner's Confirm click stays. */
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useT } from "../../../i18n";
import type { AgentOut } from "../../../api/types";
import { openChat } from "../../bubbles/queries";
import { pendingKey, usePendingRequests, useDmMessages, useSendLine } from "../../../api/dm";
import { PendingRefusal, RequestCard } from "../../bubbles/RequestCard";
import { whoAsks } from "../../bubbles/whoAsks";
import { Icon } from "../../Icon";
import { Button, Card, Field } from "../../primitives";

const SILENT_MS = 60_000;

export function LeadHandOff({ assistant, line, command, disabled, onActive }: { assistant: AgentOut; line: string; command: string; disabled: boolean; onActive: (active: boolean) => void }) {
  const { t } = useT();
  const qc = useQueryClient();
  const send = useSendLine(assistant.id);
  const [sent, setSent] = useState<{ id: string; at: string } | null>(null);
  const [silent, setSilent] = useState(false);
  const seenCard = useRef(false);
  const active = sent !== null && !silent;
  const pendingQuery = usePendingRequests(active);
  const pending = pendingQuery.data;
  const messages = useDmMessages(assistant.id, active, active ? 3000 : false).data;
  const card = sent ? pending?.find((r) => r.messageId === sent.id) ?? null : null;
  if (card) seenCard.current = true;
  const reply = sent && !card && !seenCard.current
    ? (messages?.pages.flatMap((p) => p.messages) ?? []).filter((m) => m.author.id === assistant.id && m.createdAt > sent.at).sort((a, b) => (a.createdAt < b.createdAt ? 1 : -1))[0] ?? null
    : null;
  const phase = sent === null ? "idle" : silent ? "silent" : card ? "card" : seenCard.current ? "creating" : reply ? "reply" : "waiting";

  /* The pending list refreshes every 15 s by itself; while we wait for the card it is read every 3 s (not in a hidden tab), the same cached list. */
  useEffect(() => {
    if (!active) return;
    const id = setInterval(() => { if (document.visibilityState === "visible") void qc.invalidateQueries({ queryKey: pendingKey }); }, 3000);
    return () => clearInterval(id);
  }, [active, qc]);
  useEffect(() => { onActive(phase === "waiting" || phase === "card" || phase === "creating"); }, [phase, onActive]);
  /* No card and no answer, or no lead after the click, for a minute: the assistant does not react. */
  useEffect(() => {
    if (phase !== "waiting" && phase !== "creating") return;
    const id = setTimeout(() => setSilent(true), SILENT_MS);
    return () => clearTimeout(id);
  }, [phase]);
  function again() { seenCard.current = false; setSilent(false); setSent(null); send.reset(); }
  function go() {
    if (disabled || send.isPending || phase !== "idle") return;
    send.mutate(line, { onSuccess: (r) => { seenCard.current = false; setSilent(false); setSent({ id: r.message.id, at: r.message.createdAt }); } });
  }
  return (
    <div className="wizard-group" data-testid="lead-handoff" data-phase={phase}>
      <Field control="code" id="ask-assistant-line" label={t("newlead.line.label", { name: assistant.displayName })} value={line} hint={t("newlead.line.hint", { name: assistant.displayName })} />
      <Field control="code" id="ask-assistant-command" label={t("newlead.command.label")} value={command} />
      {phase === "idle" ? (
        <div className="notice-actions">
          <Button variant="primary" size="sm" icon={send.isPending ? <span className="spinner" aria-hidden="true" /> : <Icon name="inbox" size="sm" />} aria-disabled={disabled || send.isPending || undefined} onClick={go}>{t("newlead.send")}</Button>
          <span className="hint">{t("newlead.send.hint")}</span>
        </div>
      ) : null}
      {send.isError ? <p className="hint" role="alert" data-testid="lead-send-failed">{t("newlead.sendFailed")}</p> : null}
      {phase === "waiting" ? <p className="hint" role="status" data-testid="lead-waiting"><span className="spinner" aria-hidden="true" /> {t("newlead.waiting", { name: assistant.displayName })}</p> : null}
      {active ? <PendingRefusal error={pendingQuery.error} /> : null}
      {phase === "card" && card ? <><p className="hint" role="status"><span className="spinner" aria-hidden="true" /> {t("newlead.card", { name: whoAsks(t, card.agent, card.agentName) })}</p><RequestCard request={card} /></> : null}
      {phase === "creating" ? <p className="hint" role="status" data-testid="lead-creating"><span className="spinner" aria-hidden="true" /> {t("newlead.creating")}</p> : null}
      {phase === "reply" && reply ? (
        <Card variant="notice" role="status" data-testid="lead-reply">
          <Card.Body>
            <p className="notice-text"><span className="notice-title"><Icon name="inbox" size="sm" />{t("newlead.reply.title", { name: assistant.displayName })}</span><span className="notice-hint">{reply.bodyText}</span></p>
            <div className="notice-actions">
              <Button size="sm" variant="primary" onClick={() => openChat(assistant.id)}>{t("newlead.reply.open")}</Button>
              <Button size="sm" onClick={again}>{t("newlead.again")}</Button>
            </div>
          </Card.Body>
        </Card>
      ) : null}
      {phase === "silent" ? (
        <Card variant="notice" state="attention" role="status" data-testid="lead-silent">
          <Card.Body>
            <p className="notice-text"><span className="notice-title"><Icon name="alert" size="sm" />{t("newlead.silent.title", { name: assistant.displayName })}</span><span className="notice-hint">{t("newlead.silent.text")}</span></p>
            <div className="notice-actions"><Button size="sm" onClick={again}>{t("newlead.again")}</Button><Button size="sm" variant="ghost" onClick={() => openChat(assistant.id)}>{t("newlead.reply.open")}</Button></div>
          </Card.Body>
        </Card>
      ) : null}
    </div>
  );
}
