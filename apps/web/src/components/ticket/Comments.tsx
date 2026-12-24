/* Threaded comments: roots in the order given (newest thread first, CL-524), each with its replies flat under it (a reply to a reply keeps the root's
   thread, as in design/ticket.html). System comments (kind "system") render from i18n `system.<code>`. */
import { Fragment, useState } from "react";
import type { CommentOut, PrincipalRef, SystemCommentBody, Ticket } from "../../api/types";
import { useT } from "../../i18n";
import { Avatar } from "../Avatar";
import { CommentArticle } from "./CommentParts";
import { Composer } from "./Composer";
import { groupThread } from "./groupThread";
import { Button } from "../primitives";
import { ticketKeys } from "../../api/keys";
import { EraseText, ErasedLine } from "./Erase";
import { DeleteComment } from "./Removal";
import { Linkified, RichView } from "./Rich";
import { Time } from "../Time";

const isSystemBody = (b: CommentOut["body"]): b is SystemCommentBody => !!b && "system" in b;

function Actor({ author }: { author: PrincipalRef }) {
  const { t } = useT();
  return (
    <>
      <span className="actor-name">{author.displayName}</span>
      {author.kind === "agent" ? <span className="actor-tag">{t("ticket.comment.agent")}</span> : null}
    </>
  );
}

function SystemLine({ c, highlight }: { c: CommentOut; highlight: boolean }) {
  const { t } = useT();
  /* Server detail codes (delivery retry/uncertain/unroutable); an unknown one is shown as sent. */
  const details: Record<string, string> = {
    agent_blocked: t("ticket.system.detail.agent_blocked"),
    session_down: t("ticket.system.detail.session_down"),
    timeout: t("ticket.system.detail.timeout"),
    prompt_stalled: t("ticket.system.detail.prompt_stalled"),
    crashed: t("ticket.system.detail.crashed"),
    agent_missing: t("ticket.system.detail.agent_missing"),
    route_refused: t("ticket.system.detail.route_refused"),
  };
  const info = isSystemBody(c.body) ? c.body.system : null;
  const code = info?.code ?? c.systemCode;
  return (
    <li className="system-line" id={`c-${c.id}`} data-highlight={highlight || undefined} data-testid="system-comment" data-code={code ?? undefined}>
      <Avatar kind="system" name="postman" size="xs" />
      <span>
        {code ? t(`system.${code}`, { lead: info?.lead ?? "" }) : c.author.displayName}
        {info?.detail ? <> · {t("ticket.comment.systemDetail", { detail: details[info.detail] ?? info.detail })}</> : null}
        {" · "}
        <Time iso={c.createdAt} kind="moment" />
      </span>
    </li>
  );
}

interface ItemProps {
  c: CommentOut;
  ticketRef: string;
  ticket: Ticket;
  isReply: boolean;
  replies?: CommentOut[];
  highlightId: string | null;
  replyingTo: string | null;
  setReplyingTo: (id: string | null) => void;
}

function CommentItem({ c, ticketRef, ticket, isReply, replies = [], highlightId, replyingTo, setReplyingTo }: ItemProps) {
  const { t } = useT();
  if (c.kind === "system") return <SystemLine c={c} highlight={highlightId === c.id} />;
  const name = c.author.displayName;
  return (
    <CommentArticle
      id={c.id}
      highlight={highlightId === c.id}
      isReply={isReply}
      author={c.author}
      label={t(isReply ? "ticket.comment.replyBy" : "ticket.comment.by", { name })}
      who={<Actor author={c.author} />}
      createdAt={c.createdAt}
      edited={c.editedAt ? t("ticket.comment.edited") : null}
    >
      {c.erased ? (
        <ErasedLine erased={c.erased} />
      ) : c.deletedAt ? (
        <p className="muted">{t("ticket.comment.deleted")}</p>
      ) : c.body && !isSystemBody(c.body) ? (
        <RichView body={c.body} className="comment-body prose prose-sm" />
      ) : (
        <div className="comment-body prose prose-sm"><p><Linkified text={c.bodyMarkdown ?? ""} /></p></div>
      )}
      {!c.deletedAt || c.canErase ? (
        <div className="comment-actions">
          {!c.deletedAt ? (
            <Button variant="ghost" aria-label={`${t("ticket.comment.reply")} · ${name}`} onClick={() => setReplyingTo(replyingTo === c.id ? null : c.id)}>
              {t("ticket.comment.reply")}
            </Button>
          ) : null}
          {c.canDelete ? <DeleteComment files={c.attachments} author={name} path={`/api/comments/${encodeURIComponent(c.id)}`} home="ticket" refresh={[ticketKeys.one(ticketRef)]} /> : null}
          {c.canErase ? <EraseText kind={c.canErase} author={name} path={`/api/comments/${encodeURIComponent(c.id)}`} editedAt={c.editedAt} refresh={[ticketKeys.one(ticketRef)]} /> : null}
        </div>
      ) : null}
      {replyingTo === c.id ? (
        <Composer ticketRef={ticketRef} replyTo={c} autoFocus onDone={() => setReplyingTo(null)} />
      ) : null}
      {replies.length > 0 ? (
        <ol className="replies" data-testid={`replies-${c.id}`}>
          {replies.map((r) => (
            <CommentItem key={r.id} c={r} ticketRef={ticketRef} ticket={ticket} isReply highlightId={highlightId} replyingTo={replyingTo} setReplyingTo={setReplyingTo} />
          ))}
        </ol>
      ) : null}
    </CommentArticle>
  );
}

/* CL-524 step 2: `markerBefore` is the root id of the first thread already read: the line "Already read" is drawn above it (new threads above the line, read ones below). */
export function CommentThread({ comments, ticketRef, ticket, highlightId = null, markerBefore = null }: { comments: CommentOut[]; ticketRef: string; ticket: Ticket; highlightId?: string | null; markerBefore?: string | null }) {
  const { t } = useT();
  const [replyingTo, setReplyingTo] = useState<string | null>(null);
  const { roots, byRoot } = groupThread(comments);
  return (
    <ol className="thread" data-testid="thread">
      {roots.map((root) => (
        <Fragment key={root.id}>
          {root.id === markerBefore ? <li className="system-line" data-marker="" data-testid="read-before"><span>{t("ticket.activity.readBefore")}</span></li> : null}
          <CommentItem
            c={root}
            isReply={false}
            replies={byRoot.get(root.id)}
            ticketRef={ticketRef}
            ticket={ticket}
            highlightId={highlightId}
            replyingTo={replyingTo}
            setReplyingTo={setReplyingTo}
          />
        </Fragment>
      ))}
    </ol>
  );
}
