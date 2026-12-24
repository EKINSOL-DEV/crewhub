/* Quick ask (PLAN §9): one field and one receiver, the Inbox lead or a project. A project resolves to its lead, shown as
   "→ lead" before sending. POST /api/quick-ask {text, target, attachmentIds?}; the answer names the new ticket.
   Files (Attach, paste, drop) upload one per request through the editor's POST /api/attachments path (T9b) and wait
   as chips under the field; removing a chip deletes the draft. Send waits for running uploads. */
import { useProjectsAuthed } from "../board/queries";
import { useId, useRef, useState, type ChangeEvent, type ClipboardEvent, type DragEvent, type FormEvent, type KeyboardEvent } from "react";
import { Link } from "react-router-dom";
import { deleteAttachment } from "../../api/attachments";
import { useOnboarding, wizardOpen } from "../../api/onboarding";
import type { PrincipalRef } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Avatar } from "../Avatar";

import { Icon } from "../Icon";
import { Button, Chip, Field, isSendChord } from "../primitives";
import { MAX_UPLOAD_BYTES, postFile, uploadErrorCode } from "../richtext/paste";
import { uploadErrorKey } from "../richtext/RichTextEditor";
import { useToast } from "../Toast";
import { useQuickAsk } from "../../api/dashboard";
import "../board/board.css";
import "./dashboard.css";

const INBOX_KEY = "IN";
/* The wire word for "the Inbox" (the server resolves it to the Inbox project, so changing the Inbox lead never breaks it). It is a token,
   never shown: the receiver is displayed by the Inbox lead's own name. */
const INBOX_TARGET = "inbox"; // the neutral wire token for the Inbox (the old word "g-man" is still accepted by the server for one release)
const MAX_FILES = 10;

/** A file under the field: `id` arrives when the upload is done. */
interface Draft {
  key: number;
  name: string;
  id: string | null;
}

export function QuickAsk() {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const all = useProjectsAuthed().data?.projects ?? [];
  /* The Inbox project (key IN) is where the Inbox lead's tickets live: it is the Inbox entry, not a project to pick. */
  const inbox = all.find((p) => p.key === INBOX_KEY);
  const projects = all.filter((p) => p.key !== INBOX_KEY);
  const ask = useQuickAsk();
  const [text, setText] = useState("");
  const [target, setTarget] = useState(INBOX_TARGET);
  /* CL-265: while the wizard is open and its lead step is still pending nobody reads the Inbox, so the box is off (an admin only: GET
     /api/onboarding is admin-only, so a non-admin's box stays as it was). */
  const { isAdmin } = useSession();
  const onboarding = useOnboarding(isAdmin).data;
  const off = wizardOpen(onboarding) && onboarding?.steps.find((s) => s.step === "lead")?.state === "pending";
  const [sent, setSent] = useState<{ key: string; lead: string } | null>(null);
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const field = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const queue = useRef<Promise<void>>(Promise.resolve());
  const nextKey = useRef(1);
  const removed = useRef(new Set<number>());
  const count = useRef(0); // drafts held or uploading, kept in step with `drafts` for the synchronous limit check
  const id = useId();
  const uploading = drafts.some((d) => d.id === null);

  const project = projects.find((p) => p.slug === target);
  const inboxLead: PrincipalRef = inbox?.lead ?? { id: "inbox", kind: "agent", displayName: t("ask.inbox") };
  const lead = project ? project.lead : inboxLead;
  const role = project ? t("ask.roleLead", { project: project.name }) : t("ask.roleInbox");

  const discard = (attachmentId: string) => void deleteAttachment(attachmentId).catch(() => undefined);

  const upload = (file: File, key: number) =>
    postFile(file).then(
      (a) => {
        if (removed.current.delete(key)) return discard(a.id); // removed while it was going up
        setDrafts((cur) => cur.map((d) => (d.key === key ? { ...d, id: a.id } : d)));
      },
      (e: unknown) => {
        if (removed.current.delete(key)) return; // already gone from the list and the count
        toast(t(uploadErrorKey(uploadErrorCode(e))));
        count.current -= 1;
        setDrafts((cur) => cur.filter((d) => d.key !== key));
      },
    );

  const attach = (files: File[]) => {
    for (const file of files) {
      if (count.current >= MAX_FILES) {
        toast(t("ask.attach.tooMany"));
        break;
      }
      if (file.size > MAX_UPLOAD_BYTES) {
        toast(t(uploadErrorKey("payload_too_large")));
        continue;
      }
      const key = nextKey.current++;
      count.current += 1;
      setDrafts((cur) => [...cur, { key, name: file.name || t("editor.file.unnamed"), id: null }]);
      queue.current = queue.current.then(() => upload(file, key));
    }
  };
  const removeDraft = (d: Draft) => {
    if (d.id) discard(d.id);
    else removed.current.add(d.key);
    count.current -= 1;
    setDrafts((cur) => cur.filter((x) => x.key !== d.key));
    field.current?.focus();
  };
  const onPaste = (e: ClipboardEvent) => {
    const files = Array.from(e.clipboardData.files);
    if (files.length === 0 || e.clipboardData.getData("text/plain").trim() !== "") return; // pasted text wins
    e.preventDefault();
    attach(files);
  };
  const isFiles = (e: DragEvent) => e.dataTransfer.types.includes("Files");
  const onDragOver = (e: DragEvent) => {
    if (isFiles(e)) e.preventDefault();
  };
  const onDrop = (e: DragEvent) => {
    if (!isFiles(e)) return;
    e.preventDefault();
    attach(Array.from(e.dataTransfer.files));
  };

  const send = () => {
    const body = text.trim();
    if (off) return;
    if (!body) return field.current?.focus();
    if (ask.isPending || uploading) return;
    const attachmentIds = drafts.flatMap((d) => (d.id ? [d.id] : []));
    ask.mutate(
      { text: body, target, ...(attachmentIds.length > 0 ? { attachmentIds } : {}) },
      {
        onSuccess: ({ ticket }) => {
          setText("");
          setDrafts([]); // bound to the ticket now: nothing to delete
          count.current = 0;
          setSent({ key: ticket.key, lead: lead.displayName });
          toast(t("ask.sent", { lead: lead.displayName }), t("ask.sentBody", { key: ticket.key }));
        },
        onError: toastError,
      },
    );
  };
  const onPick = (e: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files ?? []);
    e.target.value = "";
    attach(files);
  };
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    send();
  };
  const onKeyDown = (e: KeyboardEvent) => {
    if (isSendChord(e)) {
      e.preventDefault();
      send();
    }
  };

  return (
    <section className="dash-ask" aria-labelledby={`${id}-title`}>
      <h2 className="sr-only" id={`${id}-title`}>{t("ask.title")}</h2>
      <form className="quickask" onSubmit={onSubmit} onDragOver={onDragOver} onDrop={onDrop}>
        <Field
          control="textarea"
          bare
          hideLabel
          label={t("ask.label")}
          ref={field}
          controlClassName="quickask-input"
          id={`${id}-text`}
          rows={2}
          placeholder={t("ask.placeholder")}
          value={text}
          disabled={off}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKeyDown}
          onPaste={onPaste}
        />
        {drafts.length > 0 ? (
          <ul className="quickask-files" aria-label={t("ask.attached")}>
            {drafts.map((d) => (
              <li key={d.key}>
                <Chip className="quickask-file" aria-busy={d.id === null} data-testid="ask-file">
                  <span className="quickask-file-name">{d.id === null ? `${d.name} · ${t("ask.attach.busy")}` : d.name}</span>
                  <Button variant="ghost" size="sm" iconOnly icon={<Icon name="x" size="sm" />} aria-label={t("ask.attach.remove", { name: d.name })} onClick={() => removeDraft(d)} />
                </Chip>
              </li>
            ))}
          </ul>
        ) : null}
        <div className="quickask-bar">
          <Button variant="ghost" size="sm" iconOnly icon={<Icon name="plus" size="sm" />} aria-label={t("ask.attach")} disabled={off} onClick={() => picker.current?.click()} />
          {/* The hidden native file picker behind the Attach button; never visible, so no primitive applies. */}
          <input ref={picker} type="file" multiple hidden tabIndex={-1} aria-hidden="true" data-testid="ask-file-input" onChange={onPick} />
          <Field
            className="quickask-to"
            control="select"
            inline
            size="sm"
            label={t("ask.to")}
            id={`${id}-to`}
            value={target}
            disabled={off}
            aria-describedby={`${id}-resolved`}
            onChange={(e) => setTarget(e.target.value)}
          >
            <option value={INBOX_TARGET}>{inboxLead.displayName}</option>
            <optgroup label={t("ask.groupProject")}>
              {projects.map((p) => (
                <option key={p.slug} value={p.slug}>{p.name}</option>
              ))}
            </optgroup>
          </Field>
          <span className="resolved" id={`${id}-resolved`} aria-live="polite" data-testid="ask-resolved">
            <Icon name="arrow-right" size="sm" />
            <Avatar kind={lead.kind} name={lead.displayName} size="xs" />
            <span>
              <strong className="actor-name">{lead.displayName}</strong> <span className="subtle">{(project ?? inbox)?.leadOff ? t("project.lead.off", { name: lead.displayName }) : role}</span>
            </span>
          </span>
          <Button variant="accent" size="sm" className="quickask-send" type="submit" disabled={off || ask.isPending || uploading} icon={<Icon name="send" size="sm" />}>
            {ask.isPending ? t("ask.sending") : t("ask.send")}
          </Button>
        </div>
      </form>
      {off ? (
        <p className="ask-off" role="status" data-testid="ask-off">
          {t("ask.off")} <Link to="/onboarding?step=lead">{t("ask.off.go")}</Link>
        </p>
      ) : null}
      <p className="ask-hints">
        <span><span className="kbd">Ctrl</span> <span className="kbd">Enter</span> {t("ask.hintSend")}</span>
        <span>{t("ask.attach.hint")}</span>
        <span>{t("ask.hintRoute")}</span>
      </p>
      {sent ? (
        <p className="ask-sent" role="status">
          {t("ask.sent", { lead: sent.lead })} · <Link to={`/t/${sent.key}`} data-testid="ask-ticket-link">{sent.key}</Link>
        </p>
      ) : null}
    </section>
  );
}
