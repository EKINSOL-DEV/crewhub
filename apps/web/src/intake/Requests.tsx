import { useContext, useState, type ReactNode } from "react";
import type { IntakeMessageOut, IntakeRequestOut, IntakeReviewOut, IntakeTriageOut } from "../api/types";
import { Button, Card, Chip, Field } from "../components/primitives";
import { Time } from "../components/Time";
import { useT } from "../i18n";
import { IntakeAccess } from "./Directory";
import { FileLinks, useAttach } from "./Files";
import type { Work } from "./Intake";
import { Text, Unseen, WholeText } from "./Whole";

export function Messages({ rows }: { rows: IntakeMessageOut[] }) {
  return rows.map((row) => (
    <div key={row.revision} className="intake-line">
      <strong>{row.author}</strong><p className="intake-message"><Text>{row.body}</Text></p>
      <FileLinks files={row.files} />
    </div>
  ));
}

function Conversation({ row, triage }: { row: IntakeRequestOut; triage?: { item: IntakeTriageOut; work: Work } }) {
  const { t } = useT();
  const ticket = row.ticket;
  return (
    <>
      <p className="intake-message"><Text>{row.body}</Text></p>
      <FileLinks files={row.files} />
      {row.reason && <div className="intake-line"><strong>{t("intake.declineReason")}</strong><p className="intake-message">{row.reason}</p></div>}
      {row.messages.length > 0 && <div className="intake-section">
        <h3>{t("intake.conversation")}</h3>
        {row.messages.map((message) => <div key={message.revision} className="stack">
          <Messages rows={[message]} />
          {triage?.item.waitingModeration.includes(message.revision) && (triage.item.own ? <p className="muted">{t("intake.ownReply")}</p> :
            <div className="cluster">
              <Button disabled={triage.work.busy} wrap onClick={() => triage.work.run((api) =>
                api.moderate({ scope: triage.item.scope, replyRevision: message.revision }))}>
                {t("intake.moderate")}
              </Button>
            </div>
          )}
        </div>)}
      </div>}
      {ticket && <div className="intake-section">
        <div className="cluster"><h3><Text>{ticket.title}</Text></h3><Chip>{t("status." + ticket.status)}</Chip></div>
        <div className="cluster">
          <Chip>{t("priority." + ticket.priority)}</Chip>
          {ticket.labels.map((label) => <Chip key={label}>{label}</Chip>)}
        </div>
        {ticket.assignee && <p className="muted">{t("intake.assignee", { name: ticket.assignee })}</p>}
        {ticket.milestone && <p className="muted">{t("intake.milestone", { name: ticket.milestone })}</p>}
        <p className="intake-message"><Text>{ticket.body}</Text></p>
        {ticket.discussion.length > 0 && <><h3>{t("intake.ticket")}</h3><Messages rows={ticket.discussion} /></>}
        {ticket.followups.length > 0 && <><h3>{t("intake.moderated")}</h3><Messages rows={ticket.followups} /></>}
      </div>}
    </>
  );
}

function Status({ row }: { row: IntakeRequestOut }) {
  const { t } = useT();
  const { outcome } = row.view;
  return <Chip className="intake-status">{outcome.status === "accepted"
    ? t("intake.accepted", { column: t("status." + outcome.destination) })
    : t("intake." + outcome.status)}</Chip>;
}

type MessageTarget =
  | { kind: "reply"; row: IntakeRequestOut }
  | { kind: "ask" | "note"; scope: IntakeTriageOut["scope"] };

const messageLabels = {
  reply: { label: "intake.message", send: "intake.reply", keep: "intake.keepDraft" },
  ask: { label: "intake.question", send: "intake.ask", keep: "intake.keepQuestion" },
  note: { label: "intake.note", send: "intake.addNote", keep: "intake.keepNote" },
};

function MessageForm({ target, work, onSent }: { target: MessageTarget; work: Work; onSent?: () => void }) {
  const { t } = useT();
  const { kind } = target;
  const labels = messageLabels[kind];
  // Each audience keeps its own draft. A refresh may change the request, its
  // triage rules or whether the reply can become a moderated ticket follow-up.
  const revision = kind === "reply" ? target.row.view.revision : JSON.stringify(target.scope);
  const [draftRevision, setDraftRevision] = useState<number | string | null>(null);
  const attach = useAttach(work.upload, work.busy);
  const stale = draftRevision !== null && draftRevision !== revision;
  return <form className={kind === "reply" ? "intake-section" : "stack"}
    onReset={() => { setDraftRevision(null); attach.clear(); onSent?.(); }} onSubmit={(event) => {
      event.preventDefault();
      if (stale || work.busy || attach.uploading) return;
      const form = event.currentTarget;
      const body = String(new FormData(form).get(kind));
      work.run((api) => kind === "reply"
        ? api.reply(target.row.requestId, { revision: target.row.view.revision, body, attachmentIds: attach.ids })
        : api[kind]({ scope: target.scope, body, attachmentIds: attach.ids }), form);
    }}>
    <Field control="textarea" name={kind} label={t(labels.label)} required maxLength={4000}
      rows={2} disabled={work.busy} hint={kind === "reply" && target.row.view.outcome.status === "accepted" && t("intake.followup")}
      onChange={(event) => setDraftRevision(event.currentTarget.value ? draftRevision ?? revision : null)} />
    {stale && <p role="alert">{t(kind === "reply" ? "intake.replyChanged" : "intake.triageChanged")}</p>}
    <div className="cluster">
      {stale && <Button wrap disabled={work.busy} onClick={() => setDraftRevision(revision)}>{t(labels.keep)}</Button>}
      {attach.control}
      <Button type="submit" disabled={work.busy || stale || attach.uploading} variant={kind === "ask" ? "primary" : "default"}>{t(labels.send)}</Button>
    </div>
    {kind === "note" && <p className="muted">{t("intake.private")}</p>}
  </form>;
}

export function Requests({ rows, work }: { rows: IntakeRequestOut[]; work: Work }) {
  const { t } = useT();
  const access = useContext(IntakeAccess);
  const attach = useAttach(work.upload, work.busy);
  return <>
    {access?.canSubmit && <Card>
      <Card.Header title={t("intake.new")} />
      <Card.Body>
        <form className="stack" onReset={attach.clear} onSubmit={(event) => {
          event.preventDefault();
          if (work.busy || attach.uploading) return;
          const form = event.currentTarget;
          const fields = new FormData(form);
          const title = String(fields.get("title"));
          const body = String(fields.get("body"));
          work.run((api) => api.submit({ title, body, attachmentIds: attach.ids }), form, "intake.sent");
        }}>
          <Field label={t("intake.title")} name="title" required maxLength={200} disabled={work.busy} />
          <Field control="textarea" label={t("intake.body")} name="body" required rows={3} maxLength={4000} disabled={work.busy} />
          <div className="cluster">{attach.control}<Button type="submit" variant="accent" disabled={work.busy || attach.uploading}>{t("intake.submit")}</Button></div>
        </form>
      </Card.Body>
    </Card>}
    {!rows.length && <p className="muted">{t("intake.empty")}</p>}
    {rows.map((row) => <Card key={row.requestId}>
      <Card.Header title={<span>{row.view.key} · <Text>{row.view.title}</Text></span>} action={<Status row={row} />} />
      <Card.Body className="stack">
        <Conversation row={row} />
        {access?.canReply && (row.view.outcome.status === "intake" || row.view.outcome.status === "accepted") && <MessageForm target={{ kind: "reply", row }} work={work} />}
      </Card.Body>
    </Card>)}
  </>;
}

/** What an open request waits for, in the closed line. */
function waitsFor(item: IntakeTriageOut): string {
  if (item.request.view.outcome.status !== "intake") return "intake.waits.moderation";
  if (item.pending) return "intake.waits.second";
  if (item.leadState === "asked") return "intake.waits.answer";
  if (item.leadState !== "review") return "intake.waits.classes";
  if (item.refused.length > 0) return "intake.waits.refused";
  return item.needsSensitive.length > 0 ? item.needsOther ? "intake.waits.other" : "intake.waits.sensitive" : "intake.waits.decision";
}

type FormName = "ask" | "note" | "classes" | "decline";

/** What a triager can do: the decision, and one form at a time. A closed form is hidden, not removed, so what was typed stays. */
function Triage({ item, work }: { item: IntakeTriageOut; work: Work }) {
  const { t } = useT();
  const access = useContext(IntakeAccess);
  const [open, setOpen] = useState<FormName | null>(null);
  if (!access) return null;
  const scope = item.scope;
  const version = JSON.stringify(scope);
  // Until there is a valid assessment, a triager names the classes. The server decides whether a second person must confirm them.
  const clarify = item.leadState !== "review";
  const done = () => setOpen(null);
  const forms: { name: FormName; label: string; body: ReactNode }[] = [
    { name: "ask", label: "intake.open.ask", body: <MessageForm target={{ kind: "ask", scope }} work={work} onSent={done} /> },
    { name: "note", label: "intake.open.note", body: <MessageForm target={{ kind: "note", scope }} work={work} onSent={done} /> },
  ];
  if (access.canClassify && !item.pending && !item.own) forms.push({
    name: "classes", label: clarify ? "intake.open.classes" : "intake.change",
    body: <form key={version} className="stack" onReset={done} onSubmit={(event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const fields = new FormData(form);
      const classes = String(fields.get("classes")).split("\n").map((name) => name.trim()).filter(Boolean);
      const reason = String(fields.get("reason"));
      work.run((api) => api[clarify ? "clarify" : "correct"]({ scope, classes, reason }), form);
    }}>
      {clarify && <p className="muted">{t("intake.second")}</p>}
      <Field control="textarea" name="classes" label={t("intake.replacement")} hint={t("intake.classesHint")} required
        disabled={work.busy} defaultValue={item.classes.join("\n")} />
      <Field name="reason" label={t("intake.reason")} required maxLength={4000} disabled={work.busy} />
      <div className="cluster"><Button type="submit" disabled={work.busy}>{t(clarify ? "intake.clarify" : "intake.correct")}</Button></div>
    </form>,
  });
  if (access.canDecline) forms.push({
    name: "decline", label: "intake.open.decline",
    body: <form key={version} className="stack" onReset={done} onSubmit={(event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const reason = String(new FormData(form).get("reason"));
      work.run((api) => api.decline({ scope, reason }), form);
    }}>
      <Field name="reason" label={t("intake.rejectReason")} required maxLength={500} disabled={work.busy} />
      <div className="cluster"><Button type="submit" variant="danger" disabled={work.busy}>{t("intake.decline")}</Button></div>
    </form>,
  });
  const decide = !clarify && !item.pending && item.refused.length === 0 && item.needsSensitive.length === 0;
  return <div className="intake-section">
    {access.canClassify && item.own && <p>{t("intake.own")}</p>}
    {decide && access.destinations.length > 0 && <div className="cluster">
      {access.destinations.map((destination) => (
        <Button key={destination} variant="primary" disabled={work.busy} wrap onClick={() => work.run((api) => api.accept({ scope, destination }))}>
          {t("intake.into", { column: t("status." + destination) })}
        </Button>
      ))}
    </div>}
    <div className="cluster">
      {forms.map(({ name, label }) => (
        <Button key={name} variant="segmented" expanded={open === name} pressed={open === name} onClick={() => setOpen(open === name ? null : name)}>{t(label)}</Button>
      ))}
    </div>
    {forms.map(({ name, body }) => <div key={name} hidden={open !== name}>{body}</div>)}
  </div>;
}

/** The assessment in words: where it stands, the classes, and what is in the way of accepting. */
function Assessment({ item }: { item: IntakeTriageOut }) {
  const { t } = useT();
  return <div className="intake-section">
    <h3>{t("intake.advice")}</h3>
    <p role="status">{t("intake.lead." + item.leadState)}</p>
    {item.evidence.map(({ name, quote }) => <div key={name} className="cluster">
      <Chip>{name}</Chip><q><Text>{quote}</Text></q>
    </div>)}
    {item.classes.length > 0 && <div className="cluster">
      <strong>{t("intake.classes")}</strong>
      {item.classes.map((name) => <Chip key={name}>{name}</Chip>)}
    </div>}
    {item.answer && <div className="intake-line" role="status">
      <span><strong>{t(item.answer.confirmed ? "intake.answer.yes" : "intake.answer.no", { name: item.answer.author })}</strong> · <Time iso={item.answer.at} /></span>
      {item.answer.reason && <p className="intake-message"><Text>{item.answer.reason}</Text></p>}
    </div>}
    {item.pending ? <>
      <p role="status">{t("intake.pending")}</p>
      <div className="cluster"><strong>{t("intake.after")}</strong>{item.pending.map((name) => <Chip key={name}>{name}</Chip>)}</div>
    </> : item.refused.length > 0 ? <p role="status">{t("intake.refused", { names: item.refused.join(", ") })}</p>
      : item.needsSensitive.length > 0 && <p role="status">{t(item.needsOther ? "intake.sensitiveOwn" : "intake.sensitive", { names: item.needsSensitive.join(", "), role: t("accessRole.sensitive_reviewer") })}</p>}
  </div>;
}

export function Inbox({ rows, work }: { rows: IntakeTriageOut[]; work: Work }) {
  const { t } = useT();
  const access = useContext(IntakeAccess);
  if (!rows.length) return <p className="muted">{t("intake.clear")}</p>;
  // Switched off here: everything stays readable, and nothing can be done with it.
  const off = access?.active === false;
  // One name for all of them: the browser closes the open request when another one opens.
  return <WholeText.Provider value>{off && <p role="status">{t("intake.off")}</p>}{rows.map((item) => <Card key={item.request.requestId} as="details" variant="accordion" name="intake-inbox">
    <Card.Summary className="intake-row">
      <Card.Title><span>{item.request.view.key} · <Text>{item.request.view.title}</Text></span></Card.Title>
      <span className="intake-meta">
        <span className="muted">{item.requester}</span>
        <Status row={item.request} />
        <span className="muted">{t(waitsFor(item))}</span>
      </span>
    </Card.Summary>
    <Card.Body className="stack">
      <p className="muted">{t("intake.requester", { name: item.requester })}</p>
      <Unseen row={item.request} />
      <Conversation row={item.request} triage={off ? undefined : { item, work }} />
      {item.request.view.outcome.status === "intake" && <>
        {item.notes.length > 0 && <div className="intake-section"><h3>{t("intake.notes")}</h3><Messages rows={item.notes} /></div>}
        <Assessment item={item} />
        {!off && <Triage item={item} work={work} />}
      </>}
    </Card.Body>
  </Card>)}</WholeText.Provider>;
}

/** One request, for the person who decides on a proposed change of its classes. A yes and a no look the same, and both are bound to the text on this page. */
export function Review({ proposal, work }: { proposal: IntakeReviewOut; work: Work }) {
  const { t } = useT();
  const [refusing, setRefusing] = useState(false);
  return <WholeText.Provider value><Card>
    <Card.Header title={<span>{proposal.key} · <Text>{proposal.title}</Text></span>} />
    <Card.Body className="stack">
      <p className="intake-message"><Text>{proposal.body}</Text></p>
      <FileLinks files={proposal.files} />
      {proposal.messages.length > 0 && <div className="intake-section"><h3>{t("intake.conversation")}</h3><Messages rows={proposal.messages} /></div>}
      {proposal.hasNotes && <p className="muted">{t("intake.review.notes")}</p>}
      <div className="intake-section stack">
        <h3>{t("intake.review.proposal")}</h3>
        <p className="muted">{t("intake.proposed", { name: proposal.author })}</p>
        <p className="intake-message"><Text>{proposal.reason}</Text></p>
        {(["before", "after"] as const).map((field) => <div key={field} className="cluster">
          <strong>{t("intake." + field)}</strong>{proposal[field].map((name) => <Chip key={name}>{name}</Chip>)}
        </div>)}
        <div className="cluster">
          <Button disabled={work.busy} onClick={() => work.run((api) => api.confirm(proposal.scope), undefined, "intake.confirmed")}>{t("intake.confirm")}</Button>
          <Button disabled={work.busy} expanded={refusing} onClick={() => setRefusing(!refusing)}>{t("intake.review.no")}</Button>
        </div>
        {/* Kept while closed: what was typed is still there. */}
        <form className="stack" hidden={!refusing} onSubmit={(event) => {
          event.preventDefault();
          const reason = String(new FormData(event.currentTarget).get("reason"));
          work.run((api) => api.refuse({ scope: proposal.scope, reason }), event.currentTarget, "intake.review.refused");
        }}>
          <Field control="textarea" name="reason" label={t("intake.review.why")} hint={t("intake.review.whyHint")} required maxLength={4000} rows={2} disabled={work.busy} />
          <div className="cluster"><Button type="submit" disabled={work.busy}>{t("intake.review.sendNo")}</Button></div>
        </form>
      </div>
    </Card.Body>
  </Card></WholeText.Provider>;
}
