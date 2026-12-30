/* CL-687 step 6: the pieces a ticket's comment thread and a report's comment thread both wrote, WITHOUT what makes them differ. Each page passes its own words, test ids, editor and request; the
   markup here is the one both had (`form.composer`, `li > article.comment`). `useCommentSend` is the rule for sending (not empty, not while an upload runs or a send is on its way, and what
   happens on the answer); `ComposerForm` is the shell of the composer around the page's editor; `CommentArticle` is the skeleton of one comment around the page's body, actions and replies. */
import { type FormEvent, type KeyboardEvent, type ReactNode, useState } from "react";
import { KeyHint } from "../../mobile/KeyHint";
import { useSession } from "../../state/session";
import { Avatar } from "../Avatar";
import { Time } from "../Time";
import { Button, isSendChord } from "../primitives";
import type { PrincipalKind } from "../../api/types";
import type { RichDoc } from "../richtext/RichTextEditor";
import { isEmptyDoc } from "./Rich";

/** `post` is the page's request; `posted` is what the page does after a send went through (its toast and `onDone`); `failed` its error rule. A send clears the editor first. */
export function useCommentSend<T = unknown>({ doc, setDoc, pending, post, posted, failed }: {
  doc: RichDoc | null; setDoc: (doc: RichDoc | null) => void; pending: boolean;
  post: (doc: RichDoc, options: { onSuccess: (answer: T) => void; onError: (e: unknown) => void }) => void; posted: (answer: T) => void; failed: (e: unknown) => void;
}) {
  const [uploading, setUploading] = useState(false);
  const canSend = !isEmptyDoc(doc) && !uploading && !pending;
  function send() {
    if (!canSend || !doc) return;
    post(doc, { onSuccess: (answer) => { setDoc(null); posted(answer); }, onError: failed });
  }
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
  return { setUploading, canSend, onSubmit, onKeyDown };
}

/** The composer's form: the person's avatar, the editor (children) in its box, the key hint, Cancel (when `onDone`) and the send button. */
export function ComposerForm({ label, reply, editorLabel, hint, cancelText, sendText, send, children }: {
  label: string; reply: boolean; editorLabel: string; hint: string; cancelText: string; sendText: string; children: ReactNode;
  send: { onSubmit: (e: FormEvent) => void; onKeyDown: (e: KeyboardEvent) => void; canSend: boolean; onDone?: () => void };
}) {
  const { principal } = useSession();
  return (
    <form className="composer" onSubmit={send.onSubmit} aria-label={label} data-reply={reply ? "true" : undefined}>
      {principal ? <Avatar kind={principal.kind} name={principal.displayName} /> : null}
      <div className="editor" onKeyDown={send.onKeyDown}>
        <div className="editor-content" role="group" aria-label={editorLabel}>
          {children}
        </div>
        <div className="editor-footer">
          <KeyHint text={hint} />
          <span className="cluster">
            {send.onDone ? <Button variant="ghost" size="sm" onClick={send.onDone}>{cancelText}</Button> : null}
            <Button variant="accent" size="sm" type="submit" disabled={!send.canSend}>{sendText}</Button>
          </span>
        </div>
      </div>
    </form>
  );
}

/** One comment: `li#c-<id> > article.comment > Avatar + div.comment-main > header` (the page's `who`, the time and the "edited" word) and then the page's own body, actions, composer and replies as children. */
export function CommentArticle({ id, highlight, isReply, author, label, who, createdAt, edited, children }: {
  id: string; highlight?: boolean; isReply: boolean; author: { kind: PrincipalKind; displayName: string }; label: string; who: ReactNode; createdAt: string; edited: string | null; children: ReactNode;
}) {
  return (
    <li id={`c-${id}`} data-highlight={highlight || undefined}>
      <article className="comment" data-actor={author.kind === "agent" ? "agent" : "person"} data-testid={isReply ? "reply" : "comment"} aria-label={label}>
        <Avatar kind={author.kind} name={author.displayName} size={isReply ? "sm" : "md"} />
        <div className="comment-main">
          <header className="comment-head">
            {who}
            <Time className="comment-time" iso={createdAt} kind="moment" />
            {edited ? <span className="muted text-xs">{edited}</span> : null}
          </header>
          {children}
        </div>
      </article>
    </li>
  );
}
