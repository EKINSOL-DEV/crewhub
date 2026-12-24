/* The comments of a report (CL-498): roots oldest first, replies flat under their root (as a ticket's), a composer with the editor of a ticket
   comment. A person's comment reaches the project lead (the server); the toast says so. */
import { useEffect, useRef, useState } from "react";
import type { ReportCommentOut } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { useProjectsAuthed } from "../board/queries";
import { Button } from "../primitives";
import { REPORT_COMMENT_MAX_ATTACHMENTS } from "../richtext/profiles";
import RichTextEditor, { type RichDoc, type RichTextEditorHandle } from "../richtext/RichTextEditor";
import { useToast } from "../Toast";
import { groupThread } from "../ticket/groupThread";
import { CommentArticle, ComposerForm, useCommentSend } from "../ticket/CommentParts";
import { FileList } from "../ticket/AttachmentList";
import { EraseText, ErasedLine } from "../ticket/Erase";
import { DeleteComment } from "../ticket/Removal";
import { FilesOf, RichView } from "../ticket/Rich";
import { reportKeys } from "../../api/keys";
import { usePostReportComment, useReportComments } from "../../api/reports";

/* The kept draft is the page's (it survives the phone/desktop layout switch, which remounts the comments, as a ticket's does); `autoFocus` puts the caret in a reply's editor when it opens. */
type Draft = { doc: RichDoc | null; setDoc: (doc: RichDoc | null) => void };

function Composer({ slug, number, reply, onDone, autoFocus, draft }: { slug: string; number: number; reply: ReportCommentOut | null; onDone?: () => void; autoFocus?: boolean; draft?: Draft }) {
  const { t } = useT();
  const { principal } = useSession();
  const { toast, toastError } = useToast();
  const post = usePostReportComment(slug, number);
  const lead = useProjectsAuthed().data?.projects.find((p) => p.slug === slug)?.lead;
  const own = useState<RichDoc | null>(null);
  const [doc, setDoc] = draft ? [draft.doc, draft.setDoc] : own;
  const editor = useRef<RichTextEditorHandle>(null);
  useEffect(() => {
    if (autoFocus) editor.current?.focus();
  }, [autoFocus]);
  const send = useCommentSend({
    doc, setDoc, pending: post.isPending,
    post: (body, handlers) => post.mutate({ body, parentId: reply?.id ?? null }, handlers),
    posted: () => {
      /* A person's comment always reaches the project lead when that is an agent (the server's `route_report_comment`); the toast says who. */
      const told = principal?.kind === "user" && lead?.kind === "agent" ? lead.displayName : null;
      toast(t("reports.comment.posted"), told ? t("reports.comment.postedText", { lead: told }) : undefined);
      onDone?.();
    },
    failed: toastError,
  });
  const label = reply ? t("reports.comment.replyingTo", { name: reply.author.displayName }) : t("reports.comment.label");
  return (
    <ComposerForm
      label={label}
      reply={!!reply}
      editorLabel={t("reports.comment.editor")}
      hint={t("reports.comment.hint")}
      cancelText={t("reports.comment.cancel")}
      sendText={t(reply ? "reports.comment.sendReply" : "reports.comment.send")}
      send={{ ...send, onDone }}
    >
      <RichTextEditor ref={editor} profile="ticket" maxAttachments={REPORT_COMMENT_MAX_ATTACHMENTS} value={doc} onChange={setDoc} placeholder={t("reports.comment.placeholder")} onUploadingChange={send.setUploading} />
    </ComposerForm>
  );
}

function Item({ c, slug, number, isReply, replies = [], replyingTo, setReplyingTo }: {
  c: ReportCommentOut; slug: string; number: number; isReply: boolean; replies?: ReportCommentOut[]; replyingTo: string | null; setReplyingTo: (id: string | null) => void;
}) {
  const { t } = useT();
  const name = c.author.displayName;
  const refresh = [reportKeys.comments(slug, number), reportKeys.one(slug, number)];
  const mine = c.attachments.filter((a) => a.canRemove); // for everybody the files stand in the text; here only those with a button
  return (
    <CommentArticle
      id={c.id}
      isReply={isReply}
      author={c.author}
      label={t(isReply ? "reports.comment.replyBy" : "reports.comment.by", { name })}
      who={<>
        <span className="actor-name">{name}</span>
        {c.author.kind === "agent" ? <span className="actor-tag">{t("reports.comment.agent")}</span> : null}
      </>}
      createdAt={c.createdAt}
      edited={c.editedAt ? t("reports.edited") : null}
    >
      {c.erased ? <ErasedLine erased={c.erased} /> : c.deletedAt ? <p className="muted">{t("reports.comment.deleted")}</p> : <FilesOf attachments={c.attachments}><RichView body={c.body} className="comment-body prose prose-sm" /></FilesOf>}
      {!c.deletedAt && mine.length > 0 ? <FileList attachments={mine} home="report" refresh={refresh} /> : null}
      {!c.deletedAt ? (
        <div className="comment-actions">
          <Button variant="ghost" aria-label={`${t("reports.comment.reply")} · ${name}`} onClick={() => setReplyingTo(replyingTo === c.id ? null : c.id)}>{t("reports.comment.reply")}</Button>
          {c.canDelete ? <DeleteComment files={c.attachments} author={name} path={`/api/projects/${encodeURIComponent(slug)}/reports/${number}/comments/${encodeURIComponent(c.id)}`} home="report" refresh={refresh} /> : null}
        </div>
      ) : c.canErase ? (
        <div className="comment-actions">
          <EraseText kind="report" author={name} path={`/api/projects/${encodeURIComponent(slug)}/reports/${number}/comments/${encodeURIComponent(c.id)}`} editedAt={c.editedAt} refresh={refresh} />
        </div>
      ) : null}
      {replyingTo === c.id ? <Composer slug={slug} number={number} reply={c} autoFocus onDone={() => setReplyingTo(null)} /> : null}
      {replies.length > 0 ? (
        <ol className="replies">
          {replies.map((r) => <Item key={r.id} c={r} slug={slug} number={number} isReply replyingTo={replyingTo} setReplyingTo={setReplyingTo} />)}
        </ol>
      ) : null}
    </CommentArticle>
  );
}

export function ReportComments({ slug, number, draft }: { slug: string; number: number; draft?: Draft }) {
  const { t } = useT();
  const list = useReportComments(slug, number);
  const [replyingTo, setReplyingTo] = useState<string | null>(null);
  const comments = list.data ?? [];
  const { roots, byRoot } = groupThread(comments);
  return (
    <section className="report-comments" aria-labelledby="report-comments-title">
      <h2 className="block-title" id="report-comments-title">{t("reports.comment.section")} <span className="badge">{comments.length}</span></h2>
      {list.isSuccess && comments.length === 0 ? <p className="muted">{t("reports.comment.none")}</p> : null}
      <ol className="thread" data-testid="report-thread">
        {roots.map((root) => <Item key={root.id} c={root} slug={slug} number={number} isReply={false} replies={byRoot.get(root.id)} replyingTo={replyingTo} setReplyingTo={setReplyingTo} />)}
      </ol>
      <Composer slug={slug} number={number} reply={null} draft={draft} />
    </section>
  );
}
