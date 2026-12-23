import { useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { useLocation } from "react-router-dom";
import type { IntakeDamagedOut, IntakeMessageOut, IntakePolicyOut, IntakeRequestOut, IntakeReviewOut, IntakeTriageOut } from "../api/types";
import { Button, Card, Chip, Field } from "../components/primitives";
import { ConfirmRow, useConfirm } from "../components/settings/confirm";
import { Time } from "../components/Time";
import { useT } from "../i18n";
import { IntakeAccess } from "./Directory";
import { Erase, ErasedText, Gone } from "./Erase";
import { FileLinks, useAttach } from "./Files";
import type { Work } from "./Intake";
import { Text, Unseen, WholeText } from "./Whole";

export function Messages({ rows }: { rows: IntakeMessageOut[] }) {
  return rows.map((row) => (
    <div key={row.revision} className="intake-line">
      <strong>{row.author}</strong>{row.body ? <p className="intake-message"><Text>{row.body}</Text></p> : <ErasedText />}
      <FileLinks files={row.files} />
    </div>
  ));
}

/** What a triager chose for a reply after the acceptance. Only who handles the request gets a name with it; the requester reads a whole sentence. */
function Outcome({ said }: { said: NonNullable<IntakeMessageOut["outcome"]> }) {
  const { t } = useT();
  const { kind, by } = said;
  const words = { key: said.key ?? "", reason: said.reason ?? t("intake.gone.title") };
  if (by === null) return <p className="intake-message" role="status"><Text>{t("intake.more.heard." + kind, words)}</Text></p>;
  if (kind === "refused") return <div className="intake-line" role="status">
    <span><strong>{said.byMe ? t("intake.more.did.refused") : t("intake.more.by.refused", { name: by || t("intake.gone.person") })}</strong> · <Time iso={said.at} /></span>
    <p className="intake-message"><Text>{words.reason}</Text></p>
  </div>;
  return <div className="intake-line" role="status">
    <span><strong>{kind === "kept" ? t("intake.onTicket") : t("intake.more.did.new", words)}</strong>{by && ` · ${by}`} · <Time iso={said.at} /></span>
  </div>;
}

/** A reply after the acceptance: keep it, make it a request of its own, or say no. The first choice counts. */
function MoreAsked({ scope, revision, work }: { scope: IntakeTriageOut["scope"]; revision: number; work: Work }) {
  const { t } = useT();
  const [refusing, setRefusing] = useState(false);
  const reply = { scope, replyRevision: revision };
  return <div className="intake-section">
    <p>{t("intake.more.ask")}</p>
    <div className="stack">
      <p className="muted">{t("intake.moderateReads")}</p>
      <div className="cluster"><Button disabled={work.busy} wrap onClick={() => work.run((api) => api.moderate(reply))}>{t("intake.moderate")}</Button></div>
    </div>
    <div className="stack">
      <p className="muted">{t("intake.more.only")}</p>
      <div className="cluster">
        <Button disabled={work.busy} wrap onClick={() => work.run((api) => api.requestFromReply(reply))}>{t("intake.more.new")}</Button>
        <Button disabled={work.busy} expanded={refusing} onClick={() => setRefusing(!refusing)}>{t("intake.more.no")}</Button>
      </div>
    </div>
    {/* Kept while closed: what was typed is still there. */}
    <form className="stack" hidden={!refusing} onSubmit={(event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const reason = String(new FormData(form).get("reason"));
      work.run((api) => api.refuseReply({ ...reply, reason }), form);
    }}>
      <Field control="textarea" name="reason" label={t("intake.more.why")} required maxLength={500} rows={2} disabled={work.busy} />
      <div className="cluster"><Button type="submit" disabled={work.busy}>{t("intake.more.no")}</Button></div>
    </form>
  </div>;
}

function Conversation({ row, triage }: { row: IntakeRequestOut; triage?: { item: IntakeTriageOut; work: Work } }) {
  const { t } = useT();
  const ticket = row.ticket;
  /* The ticket starts as a copy of the request: only what became different is worth reading again. */
  const flat = (text: string) => text.replace(/\s+/g, " ").trim();
  const onTicket = new Set(ticket?.followups.map((message) => message.revision));
  const followups = ticket?.followups.filter((message) => !row.messages.some((said) => said.revision === message.revision)) ?? [];
  return (
    <>
      <Gone gone={row.gone} />
      {row.comesFrom && <p role="note">{t(row.comesFrom.by === null ? "intake.more.from.own" : "intake.more.from.triage", { key: row.comesFrom.key })}
        {row.comesFrom.by !== null && <span className="muted"> {row.comesFrom.by && `${row.comesFrom.by} · `}<Time iso={row.comesFrom.at} /></span>}</p>}
      {row.resolution && <p role="status">{t("intake.rejectedLater")}</p>}
      {row.body && <p className="intake-message"><Text>{row.body}</Text></p>}
      <FileLinks files={row.files} />
      {row.reason && <div className="intake-line"><strong>{t("intake.declineReason")}</strong><p className="intake-message">{row.reason}</p></div>}
      {row.messages.length > 0 && <div className="intake-section">
        <h3>{t("intake.conversation")}</h3>
        {row.messages.map((message) => <div key={message.revision} className="stack">
          <Messages rows={[message]} />
          {message.outcome ? <Outcome said={message.outcome} /> : onTicket.has(message.revision) && <div className="cluster"><Chip>{t("intake.onTicket")}</Chip></div>}
          {triage?.item.waitingModeration.includes(message.revision) && (triage.item.own ? <p className="muted">{t("intake.ownReply")}</p> :
            <MoreAsked scope={triage.item.scope} revision={message.revision} work={triage.work} />)}
        </div>)}
      </div>}
      {ticket && <div className="intake-section">
        <div className="cluster"><h3>{flat(ticket.title) === flat(row.view.title) ? t("intake.theTicket") : <Text>{ticket.title}</Text>}</h3><Chip>{t(row.resolution ? "resolution." + row.resolution : "status." + ticket.status)}</Chip></div>
        <div className="cluster">
          <Chip>{t("intake.priority", { name: t("priority." + ticket.priority) })}</Chip>
          {ticket.labels.map((label) => <Chip key={label}>{label}</Chip>)}
        </div>
        {ticket.assignee && <p className="muted">{t("intake.assignee", { name: ticket.assignee })}</p>}
        {ticket.milestone && <p className="muted">{t("intake.milestone", { name: ticket.milestone })}</p>}
        {flat(ticket.body) !== flat(row.body) && <p className="intake-message"><Text>{ticket.body}</Text></p>}
        {ticket.discussion.length > 0 && <><h3>{t("intake.ticket")}</h3><Messages rows={ticket.discussion} /></>}
        {followups.length > 0 && <><h3>{t("intake.moderated")}</h3><Messages rows={followups} /></>}
      </div>}
    </>
  );
}

/** The number and the title, or that the title was erased. */
function Title({ row }: { row: IntakeRequestOut }) {
  const { t } = useT();
  return <span>{row.view.key} · {row.view.title ? <Text>{row.view.title}</Text> : <span className="muted">{t("intake.gone.title")}</span>}</span>;
}

function EraseItem({ item }: { item: IntakeTriageOut }) {
  const { request, notes } = item;
  const said = [request, ...request.messages, ...(request.ticket?.followups ?? []), ...notes];
  const files = said.flatMap((one) => one.files);
  return <Erase key={item.scope.revision} at={item.erase} files={files.filter((file, i) => files.findIndex((one) => one.id === file.id) === i)}
    ticket={request.view.outcome.status === "accepted" ? request.view.key : null} erased={said.every((one) => !one.body)} narrow={item.eraseOnly} />;
}

function Status({ row, own = false }: { row: IntakeRequestOut; own?: boolean }) {
  const { t } = useT();
  const { outcome } = row.view;
  return <Chip className="intake-status">{row.resolution ? t("resolution." + row.resolution) : outcome.status === "accepted"
    ? t("intake.accepted", { column: t("status." + outcome.destination) })
    : t(own && outcome.status === "intake" ? "intake.withTeam" : "intake." + outcome.status)}</Chip>;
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
  const access = useContext(IntakeAccess);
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
    {kind === "reply" && target.row.view.outcome.status === "accepted" && access?.canSubmit && <p className="muted">{t("intake.more")}</p>}
    {stale && <p role="alert">{t(kind === "reply" ? "intake.replyChanged" : "intake.triageChanged")}</p>}
    <div className="cluster">
      {stale && <Button wrap disabled={work.busy} onClick={() => setDraftRevision(revision)}>{t(labels.keep)}</Button>}
      {attach.control}
      <Button type="submit" disabled={work.busy || stale || attach.uploading} variant={kind === "ask" ? "primary" : "default"}>{t(labels.send)}</Button>
    </div>
    {kind === "note" && <p className="muted">{t("intake.private")}</p>}
  </form>;
}

/** An end that somebody makes themselves: asked once more first. */
function Ask({ label, question, busy, onYes }: { label: string; question: string; busy: boolean; onYes: () => void }) {
  const { t } = useT();
  const confirm = useConfirm();
  return confirm.open ? <ConfirmRow confirm={confirm} question={t(question)} onConfirm={onYes} disabled={busy} />
    : <Button size="sm" ref={confirm.trigger} disabled={busy} onClick={confirm.ask}>{t(label)}</Button>;
}

/** The field opens on a button: with many requests the page stays short. Hidden, not removed, so what was typed stays. */
function Reply({ row, work }: { row: IntakeRequestOut; work: Work }) {
  const { t } = useT();
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  /* The button that was pressed goes away with the field: the focus goes back to the one that opened it. */
  const sent = () => { setOpen(false); box.current?.querySelector("button")?.focus(); };
  return <div ref={box} className="stack">
    <div className="cluster"><Button size="sm" expanded={open} onClick={() => setOpen(!open)}>{t("intake.open.reply")}</Button>
      {row.view.outcome.status === "intake" && <Ask label="intake.withdraw" question="intake.withdraw.ask" busy={work.busy}
        onYes={() => work.run((api) => api.withdraw(row.requestId), undefined, "intake.withdraw.done")} />}
    </div>
    <div hidden={!open}><MessageForm target={{ kind: "reply", row }} work={work} onSent={sent} /></div>
  </div>;
}

export function Requests({ rows, unreadable = [], work }: { rows: IntakeRequestOut[]; unreadable?: string[]; work: Work }) {
  const { t } = useT();
  const access = useContext(IntakeAccess);
  const attach = useAttach(work.upload, work.busy);
  /* A line of news names one request (#KEY): the page goes there, also when the person was here already. */
  const { hash } = useLocation();
  const asked = hash.slice(1), there = rows.some((row) => row.view.key === asked);
  useEffect(() => { if (there) document.getElementById(asked)?.scrollIntoView?.({ block: "start" }); }, [asked, there]);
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
          <p className="muted">{t("intake.whoReads")}</p>
          <div className="cluster">{attach.control}<Button type="submit" variant="accent" disabled={work.busy || attach.uploading}>{t("intake.submit")}</Button></div>
        </form>
      </Card.Body>
    </Card>}
    <Unreadable keys={unreadable} own />
    {!rows.length && !unreadable.length && <p className="muted">{t("intake.empty")}</p>}
    {rows.map((row) => <Card key={row.requestId} id={row.view.key}>
      <Card.Header title={<Title row={row} />} action={<Status row={row} own />} />
      <Card.Body className="stack">
        <Conversation row={row} />
        {access?.canReply && (row.view.outcome.status === "intake" || row.view.outcome.status === "accepted") && <Reply row={row} work={work} />}
      </Card.Body>
    </Card>)}
  </>;
}

/** What an open request waits for, in the closed line. */
function waitsFor(item: IntakeTriageOut): string {
  if (item.request.view.outcome.status !== "intake") return "intake.waits.moderation";
  if (!item.request.view.title) return "intake.waits.close";
  if (item.pending) return "intake.waits.second";
  if (item.answered) return "intake.waits.look";
  if (item.leadState === "asked") return "intake.waits.answer";
  if (item.leadState !== "review") return "intake.waits.classes";
  if (item.refused.length > 0) return "intake.waits.refused";
  return item.needsSensitive.length > 0 ? item.needsOther ? "intake.waits.other" : "intake.waits.sensitive" : "intake.waits.decision";
}

type FormName = "ask" | "note" | "classes" | "decline";

/** Accepting a sensitive request asks for both roles; saying yes to other classes only for the second. */
const rolesFor = (t: ReturnType<typeof useT>["t"], accept: boolean) =>
  t(accept ? "intake.roles.both" : "intake.roles.one", { triager: t("accessRole.triager"), role: t("accessRole.sensitive_reviewer") });

/** The classes of this project as ticks, each with what it leads to, and a field for a name that has no rule here. A name that cannot be a class is said before it is sent. */
function ClassesForm({ item, known, clarify, work, onDone }: { item: IntakeTriageOut; known: IntakePolicyOut["rules"]; clarify: boolean; work: Work; onDone: () => void }) {
  const { t } = useT();
  const [wrong, setWrong] = useState("");
  // What this request keeps goes before the rule of today
  const names = Object.keys({ ...known, ...item.kept });
  return <form className="stack" onReset={() => { setWrong(""); onDone(); }} onSubmit={(event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    const others = String(fields.get("others")).split("\n").map((name) => name.trim()).filter(Boolean);
    const classes = [...new Set([...fields.getAll("class").map(String), ...others])];
    const capital = others.find((name) => name !== name.toLowerCase());
    const none = others.find((name) => name === "unknown" || name === "unclassified");
    const problem = capital ? t("intake.classes.capital", { name: capital, small: capital.toLowerCase() })
      : none ? t("intake.classes.none", { name: none }) : classes.length === 0 ? t("intake.classes.pick") : "";
    setWrong(problem);
    if (!problem) work.run((api) => api[clarify ? "clarify" : "correct"]({ scope: item.scope, classes, reason: String(fields.get("reason")) }), form);
  }}>
    <p>{t(item.nobodyAfter ? "intake.secondNobody" : "intake.second", { roles: rolesFor(t, true) })}</p>
    {names.length > 0 && <Field control="custom" group label={t("intake.classes.here")} labelId={`classes-${item.request.requestId}`}>
      {names.map((name) => <Field key={name} control="checkbox" name="class" value={name} defaultChecked={item.classes.includes(name)} disabled={work.busy}
        label={<>{name} <Chip>{item.kept[name] ? t("intake.kept", { rule: t("intake." + item.kept[name]) }) : t("intake." + known[name])}</Chip></>} />)}
    </Field>}
    <Field control="textarea" name="others" rows={2} label={t(names.length > 0 ? "intake.classes.others" : "intake.replacement")} hint={t("intake.classesHint")} error={wrong || undefined}
      disabled={work.busy} defaultValue={item.classes.filter((name) => !names.includes(name)).join("\n")} onChange={() => setWrong("")} />
    <Field name="reason" label={t("intake.reason")} required maxLength={4000} disabled={work.busy} />
    <div className="cluster"><Button type="submit" disabled={work.busy}>{t(clarify ? "intake.clarify" : "intake.correct")}</Button></div>
  </form>;
}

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
  const erased = !item.request.view.title; // nobody can judge it any more: it can only be closed
  /* The form that was sent goes away: the focus goes to the line of this request, which stays. */
  const box = useRef<HTMLDivElement>(null);
  const done = () => { setOpen(null); box.current?.closest("details")?.querySelector("summary")?.focus(); };
  const forms: { name: FormName; label: string; body: ReactNode }[] = erased ? [] : [
    { name: "ask", label: "intake.open.ask", body: <MessageForm target={{ kind: "ask", scope }} work={work} onSent={done} /> },
    { name: "note", label: "intake.open.note", body: <MessageForm target={{ kind: "note", scope }} work={work} onSent={done} /> },
  ];
  if (access.canClassify && !erased && !item.pending && !item.own) forms.push({
    name: "classes", label: clarify ? "intake.open.classes" : "intake.change",
    body: <ClassesForm key={version} item={item} known={access.classes} clarify={clarify} work={work} onDone={done} />,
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
  return <div ref={box} className="intake-section">
    {erased && <p role="status">{t("intake.erased.close")}</p>}
    {access.canClassify && !erased && item.own && <p>{t("intake.own")}</p>}
    {decide && access.destinations.length > 0 && <p className="muted">{t("intake.willRead")} {t("intake.staysInTicket")}</p>}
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
function Assessment({ item, work }: { item: IntakeTriageOut; work?: Work }) {
  const { t } = useT();
  return <div className="intake-section">
    <h3>{t("intake.advice")}</h3>
    {!item.pending && <p role="status">{t("intake.lead." + item.leadState)}</p>}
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
      {item.proposal && <div className="intake-line">
        <strong>{item.proposal.mine ? t("intake.proposedByYou") : t("intake.proposed", { name: item.proposal.author })}</strong>
        <p className="intake-message"><Text>{item.proposal.reason}</Text></p>
        {work && item.proposal.mine && <div className="cluster"><Ask label="intake.retract" question="intake.retract.ask" busy={work.busy}
          onYes={() => work.run((api) => api.retract(item.scope), undefined, "intake.retract.done")} /></div>}
      </div>}
    </> : item.refused.length > 0 ? <p role="status">{t("intake.refused", { names: item.refused.join(", ") })}</p>
      : item.needsSensitive.length > 0 && <p role="status">{t(!item.needsOther ? "intake.sensitive" : item.own ? "intake.sensitiveOwn" : "intake.sensitiveNamed", { names: item.needsSensitive.join(", "), roles: rolesFor(t, true) })}</p>}
    {item.nobody && <p role="status">{item.pending || item.refused.length > 0 ? t("intake.nobodyConfirms", { roles: rolesFor(t, false) }) : t("intake.nobody", { roles: rolesFor(t, true) })}</p>}
  </div>;
}

/** Who accepted it, for a triager; also that it was the person who asked for it. */
function Accepted({ item }: { item: IntakeTriageOut }) {
  const { t } = useT();
  return item.accepted && <p><strong>{t(item.accepted.own ? "intake.acceptedOwn" : "intake.acceptedBy", { name: item.accepted.author })}</strong> · <Time iso={item.accepted.at} /></p>;
}

/** Requests that the server could not read: only their numbers are known. Whoever may erase one has the same button as at any other request. */
export function Unreadable({ keys, damaged = [], own = false }: { keys: string[]; damaged?: IntakeDamagedOut[]; own?: boolean }) {
  const { t } = useT();
  return keys.map((key) => {
    const found = damaged.find((one) => one.key === key);
    return <div key={key} className="stack">
      <p><Chip tone="warn" className="chip-wrap">{t(own ? "intake.unreadable.own" : "intake.unreadable", { key })}</Chip></p>
      {found && <>
        <Gone gone={found.gone} />
        <Erase key={found.erase?.revision} at={found.erase} files={[]} ticket={found.ticket ? key : null} erased={!!found.gone.erased && !!found.erase?.files} />
      </>}
    </div>;
  });
}

export function Inbox({ rows, unreadable = [], damaged, work }: { rows: IntakeTriageOut[]; unreadable?: string[]; damaged?: IntakeDamagedOut[]; work: Work }) {
  const { t } = useT();
  const access = useContext(IntakeAccess);
  if (!rows.length) return unreadable.length ? <Unreadable keys={unreadable} damaged={damaged} /> : <p className="muted">{t("intake.clear")}</p>;
  // Switched off here: everything stays readable, and nothing can be done with it.
  const off = access?.active === false;
  // One name for all of them: the browser closes the open request when another one opens.
  return <WholeText.Provider value>{off && <p role="status">{t("intake.off")}</p>}<Unreadable keys={unreadable} damaged={damaged} />{rows.map((item) => <Card key={item.request.requestId} as="details" variant="accordion" name="intake-inbox">
    <Card.Summary className="intake-row">
      <Card.Title><Title row={item.request} /></Card.Title>
      <span className="intake-meta">
        <span className="muted">{item.requester}</span>
        <Status row={item.request} />
        {!item.eraseOnly && <span className="muted">{t(waitsFor(item))}</span>}
      </span>
    </Card.Summary>
    <Card.Body className="stack">
      <p className="muted">{t("intake.requester", { name: item.requester })}</p>
      <Accepted item={item} />
      <Unseen row={item.request} />
      <Conversation row={item.request} triage={off || item.eraseOnly ? undefined : { item, work }} />
      {item.request.view.outcome.status === "intake" && <>
        {item.notes.length > 0 && <div className="intake-section"><h3>{t("intake.notes")}</h3><Messages rows={item.notes} /></div>}
        {!item.eraseOnly && item.request.view.title && <Assessment item={item} work={off ? undefined : work} />}
        {!off && !item.eraseOnly && <Triage item={item} work={work} />}
      </>}
      <EraseItem item={item} />
    </Card.Body>
  </Card>)}</WholeText.Provider>;
}

/** One request that ended, as a triager reads it back: nothing can be done with it here. */
export function ClosedRequest({ item }: { item: IntakeTriageOut }) {
  const { t } = useT();
  return <WholeText.Provider value><Card as="details" variant="accordion" name="intake-closed">
    <Card.Summary className="intake-row">
      <Card.Title><Title row={item.request} /></Card.Title>
      <span className="intake-meta"><span className="muted">{item.accepted?.own ? t("intake.acceptedOwn", { name: item.accepted.author }) : item.requester}</span><Status row={item.request} /></span>
    </Card.Summary>
    <Card.Body className="stack">
      <Accepted item={item} />
      <Conversation row={item.request} />
      {item.notes.length > 0 && <div className="intake-section"><h3>{t("intake.notes")}</h3><Messages rows={item.notes} /></div>}
      <EraseItem item={item} />
    </Card.Body>
  </Card></WholeText.Provider>;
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
