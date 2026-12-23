/* Comment composer (top level or inline reply). Ctrl+Enter sends; send is disabled while the editor reports an upload. */
import { useEffect, useImperativeHandle, useRef, useState, type Ref } from "react";
import type { CommentOut, CommentResponse, Ticket } from "../../api/types";
import { useT } from "../../i18n";
import { ComposerForm, useCommentSend } from "./CommentParts";
import RichTextEditor, { type RichDoc, type RichTextEditorHandle } from "../richtext/RichTextEditor";
import { useToast } from "../Toast";
import { usePostComment } from "../../api/tickets";

interface Props {
  ticketRef: string;
  ticket: Ticket;
  /** The comment being answered; its root becomes the thread. Null = a new top-level comment. */
  replyTo?: CommentOut | null;
  onDone?: () => void;
  autoFocus?: boolean;
  /** A handle a page can ask to put the caret in this composer's editor (the `r` key of the ticket page). */
  editorRef?: Ref<RichTextEditorHandle>;
  /** A draft kept by the page: it survives a tab switch and the phone/desktop layout switch (CL-113), which remount this form. */
  draft?: { doc: RichDoc | null; setDoc: (doc: RichDoc | null) => void };
}

export function Composer({ ticketRef, ticket, replyTo = null, onDone, autoFocus, editorRef, draft }: Props) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const post = usePostComment(ticketRef);
  const own = useState<RichDoc | null>(null);
  const [doc, setDoc] = draft ? [draft.doc, draft.setDoc] : own;
  const editor = useRef<RichTextEditorHandle>(null);
  useImperativeHandle(editorRef, () => ({ focus: (options) => editor.current?.focus(options) ?? false }), []);
  /* The editor has no autoFocus prop, so focus goes through its handle. */
  useEffect(() => {
    if (autoFocus) editor.current?.focus();
  }, [autoFocus]);
  const send = useCommentSend<CommentResponse>({
    doc, setDoc, pending: post.isPending,
    post: (body, handlers) => post.mutate({ body, parentId: replyTo?.id ?? null }, handlers),
    posted: ({ staysInReview, askerGoesOn }) => {
      /* postman only forwards to an agent assignee; otherwise there is nothing to promise. */
      const agent = ticket.assignee?.kind === "agent" ? ticket.assignee.displayName : null;
      const said = [staysInReview ? t("ticket.composer.staysInReview") : null, askerGoesOn ? t("ticket.composer.askerGoesOn") : null, agent ? t("ticket.composer.postedText", { lead: agent }) : null].filter(Boolean);
      toast(t("ticket.composer.posted"), said.join(" ") || undefined);
      onDone?.();
    },
    failed: toastError,
  });

  const label = replyTo ? t("ticket.comment.replyingTo", { name: replyTo.author.displayName }) : t("ticket.composer.label");
  return (
    <ComposerForm
      label={label}
      reply={!!replyTo}
      editorLabel={t("ticket.composer.editor")}
      hint={t("ticket.composer.hint")}
      cancelText={t("ticket.comment.cancelReply")}
      sendText={t(replyTo ? "ticket.composer.reply" : "ticket.composer.send")}
      send={{ ...send, onDone }}
    >
      <RichTextEditor ref={editor} profile="ticket" value={doc} onChange={setDoc} placeholder={t("ticket.composer.placeholder")} onUploadingChange={send.setUploading} />
    </ComposerForm>
  );
}
