/* Editing a ticket's title and description on its page (CL-42). Both send `version` (the CAS the API checks). The version is
   captured when editing STARTS, not when Save is pressed: a change by someone else in between is a 409, never a silent
   overwrite. On a 409 the draft stays on screen (it is the person's text), Save is off and the message says to reload.
   The server allows both edits in every status, archived included (only assignee, waiting-on and moves wake a lane). */
import { KeyHint } from "../../mobile/KeyHint";
import { createContext, useContext, useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { deleteAttachment } from "../../api/attachments";
import { ApiError } from "../../api/client";
import type { RichBody, Ticket } from "../../api/types";
import { useT } from "../../i18n";
import { useShortcutHandler } from "../../state/shortcutHandlers";
import { Button, Field } from "../primitives";
import RichTextEditor, { type RichDoc, type RichTextEditorHandle } from "../richtext/RichTextEditor";
import { useToast } from "../Toast";
import { usePatchTicket } from "../../api/tickets";
import { isEmptyDoc, RichView } from "./Rich";

export const TITLE_MAX = 200;

/* The title and the description can be open together and save independently, so they share ONE captured version: the ticket
   version when the first of them was opened. Saving one moves it to the version the save returned (nobody else touched the
   ticket in between, or the save would have been a 409), so the other one's Save is not a false "someone else" conflict. It is
   dropped when both are closed. */
type Part = "title" | "body";
interface Shared {
  base: number | null;
  open: readonly Part[];
  begin: (part: Part, current: number) => void;
  end: (part: Part) => void;
  advance: (version: number) => void;
}
const Ctx = createContext<Shared | null>(null);

export function TicketEditProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<{ base: number | null; open: readonly Part[] }>({ base: null, open: [] });
  const value: Shared = {
    ...state,
    begin: (part, current) => setState((s) => ({ base: s.base ?? current, open: s.open.includes(part) ? s.open : [...s.open, part] })),
    end: (part) =>
      setState((s) => {
        const open = s.open.filter((p) => p !== part);
        return { base: open.length ? s.base : null, open };
      }),
    advance: (version) => setState((s) => (s.base === null ? s : { ...s, base: version })),
  };
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

/** One part's edit in progress. `version` is the captured one while any part is open, else it follows `current`. */
export function useEditSession(part: Part, current: number) {
  const shared = useContext(Ctx);
  if (!shared) throw new Error("useEditSession needs a TicketEditProvider");
  /* CL-474: a part that goes away while it is being edited (the phone's Activity section replaces Details) ends its edit; the provider would keep it open and the
     part would come back as an empty editor. `end` only uses functional state updates, so the first one is good for every later render and for the unmount. */
  const [end] = useState(() => shared.end);
  useEffect(() => () => end(part), [end, part]);
  return {
    editing: shared.open.includes(part),
    version: shared.base ?? current,
    start: () => shared.begin(part, current),
    stop: () => shared.end(part),
    advance: shared.advance,
  };
}

type Session = ReturnType<typeof useEditSession>;

/* One save of one field, with the conflict state. `save` sends the captured version; a save that worked moves the shared
   version to the one it returned and closes the edit. `reset` clears a conflict (a new edit, or a discard). */
function useSaveEdit(ticketRef: string, ticket: Ticket, session: Session) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const patch = usePatchTicket(ticketRef);
  const [conflict, setConflict] = useState(false);
  return {
    saving: patch.isPending,
    conflict,
    reset: () => setConflict(false),
    save: (fields: { title?: string; body?: RichBody | null }) =>
      patch.mutate(
        { version: session.version, ...fields },
        {
          onSuccess: (res) => {
            toast(t("ticket.saved", { key: ticket.key }));
            session.advance(res.ticket.version);
            session.stop();
          },
          onError: (e) => (e instanceof ApiError && e.status === 409 ? setConflict(true) : toastError(e)),
        },
      ),
  };
}

/* After Save, Cancel or Esc the focus goes back to the button that opened the edit, not to the top of the page. */
function useReturnFocus(testId: string, editing: boolean) {
  const was = useRef(false);
  useEffect(() => {
    if (was.current && !editing) document.querySelector<HTMLElement>(`[data-testid="${testId}"]`)?.focus();
    was.current = editing;
  }, [editing, testId]);
}

function Conflict() {
  const { t } = useT();
  return (
    <p className="text-sm" role="alert" data-testid="edit-conflict">
      <strong>{t("ticket.conflictTitle")}.</strong> {t("ticket.edit.conflictKept")}
    </p>
  );
}

export function TitleEdit({ ticketRef, ticket }: { ticketRef: string; ticket: Ticket }) {
  const { t } = useT();
  const session = useEditSession("title", ticket.version);
  const { editing } = session;
  const [draft, setDraft] = useState("");
  const edit = useSaveEdit(ticketRef, ticket, session);
  useReturnFocus("edit-title", editing);
  const title = draft.trim();
  const canSave = title !== "" && !edit.saving && !edit.conflict;
  const close = () => {
    edit.reset();
    session.stop();
  };
  const submit = () => {
    if (!canSave) return;
    if (title === ticket.title) return close();
    edit.save({ title });
  };
  return (
    <div className="ticket-head">
      <h1 className={editing ? "ticket-title sr-only" : "ticket-title"} id="ticket-title">{ticket.title}</h1>
      {editing ? (
        <form
          className="ticket-title-edit stack grow"
          data-testid="title-edit"
          onSubmit={(e) => {
            e.preventDefault();
            submit();
          }}
        >
          <Field
            id="ticket-title-input"
            label={t("ticket.edit.titleLabel")}
            hideLabel
            autoFocus
            maxLength={TITLE_MAX}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e: KeyboardEvent) => {
              if (e.key === "Escape") {
                e.preventDefault();
                close();
              }
            }}
          />
          {edit.conflict ? <Conflict /> : null}
          <div className="cluster">
            <Button size="sm" variant="ghost" onClick={close}>{edit.conflict ? t("ticket.edit.discard") : t("ticket.edit.cancel")}</Button>
            <Button size="sm" variant="primary" type="submit" disabled={!canSave}>{t("ticket.edit.save")}</Button>
          </div>
        </form>
      ) : (
        <Button
          size="sm"
          variant="ghost"
          data-testid="edit-title"
          onClick={() => {
            edit.reset();
            setDraft(ticket.title);
            session.start();
          }}
        >
          {t("ticket.edit.title")}
        </Button>
      )}
    </div>
  );
}

/* The description as one paragraph per line, the way the server turns Markdown text into an envelope. */
export const paragraphs = (text: string): RichDoc => ({
  v: 1,
  profile: "ticket",
  doc: { type: "doc", content: text.split(/\r?\n/).filter((l) => l.trim() !== "").map((line) => ({ type: "paragraph", content: [{ type: "text", text: line }] })) },
});

/* The attachments a document points at (inline images by their source, files by `attachmentId`). */
export function attachmentIds(node: unknown, out = new Set<string>()): Set<string> {
  const n = node as { type?: string; attrs?: { src?: string; attachmentId?: string }; content?: unknown[] } | null;
  if (!n || typeof n !== "object") return out;
  const fromSrc = /^\/api\/attachments\/(at_[0-9A-Z]{12})\/raw$/.exec(n.attrs?.src ?? "");
  if (n.type === "image" && fromSrc) out.add(fromSrc[1]);
  if (n.type === "fileAttachment" && n.attrs?.attachmentId) out.add(n.attrs.attachmentId);
  for (const c of n.content ?? []) attachmentIds(c, out);
  return out;
}

export function BodyEdit({ ticketRef, ticket }: { ticketRef: string; ticket: Ticket }) {
  const { t } = useT();
  const session = useEditSession("body", ticket.version);
  const { editing } = session;
  const [doc, setDoc] = useState<RichDoc | null>(null);
  const [uploading, setUploading] = useState(false);
  const edit = useSaveEdit(ticketRef, ticket, session);
  useReturnFocus("edit-body", editing);
  const canSave = !edit.saving && !edit.conflict && !uploading;
  const editor = useRef<RichTextEditorHandle>(null);

  const start = () => {
    /* `e` while editing only brings the caret back: it must not reset the draft or the captured version. */
    if (editing) return void editor.current?.focus();
    edit.reset();
    setDoc(ticket.body ? (ticket.body as RichDoc) : ticket.bodyMarkdown ? paragraphs(ticket.bodyMarkdown) : null);
    setUploading(false);
    session.start();
  };
  useShortcutHandler("edit", start); /* the `e` key (CL-42) */
  useEffect(() => {
    if (editing) editor.current?.focus();
  }, [editing]);

  /* Cancel and Discard: what this edit uploaded and the ticket does not hold is deleted (an unbound draft, like QuickAsk's). */
  const cancel = () => {
    const kept = attachmentIds(ticket.body);
    for (const id of attachmentIds(doc?.doc)) if (!kept.has(id)) void deleteAttachment(id).catch(() => undefined);
    edit.reset();
    session.stop();
  };
  const submit = () => {
    if (!canSave) return;
    edit.save({ body: isEmptyDoc(doc) ? null : (doc as RichBody) });
  };
  if (!editing)
    return (
      <div className="ticket-body-read">
        {ticket.body ? (
          <RichView body={ticket.body} />
        ) : ticket.bodyMarkdown ? (
          <div className="prose"><p>{ticket.bodyMarkdown}</p></div>
        ) : (
          <p className="muted">{t("ticket.noBody")}</p>
        )}
        <p>
          <Button size="sm" data-testid="edit-body" onClick={start}>{t("ticket.edit.body")}</Button>
        </p>
      </div>
    );
  return (
    <form
      className="editor"
      data-testid="body-edit"
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
      onKeyDown={(e) => {
        if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
          e.preventDefault();
          submit();
        } else if (e.key === "Escape" && !(e.target instanceof HTMLInputElement) && !e.currentTarget.querySelector('[aria-expanded="true"]')) {
          /* Not while a toolbar menu or the link box is open: Esc closes those first. */
          e.preventDefault();
          cancel();
        }
      }}
    >
      <div className="editor-content" role="group" aria-label={t("ticket.edit.bodyLabel")}>
        <RichTextEditor ref={editor} profile="ticket" value={doc} onChange={setDoc} placeholder={t("ticket.new.bodyPlaceholder")} onUploadingChange={setUploading} />
      </div>
      {edit.conflict ? <div className="editor-footer"><Conflict /></div> : null}
      <div className="editor-footer">
        <KeyHint text={t("ticket.edit.bodyHint")} phoneText={t("ticket.edit.bodyHint.phone")} />
        <span className="cluster">
          <Button size="sm" variant="ghost" onClick={cancel}>{edit.conflict ? t("ticket.edit.discard") : t("ticket.edit.cancel")}</Button>
          <Button size="sm" variant="primary" type="submit" disabled={!canSave}>{t("ticket.edit.save")}</Button>
        </span>
      </div>
    </form>
  );
}
