/* /p/:slug/threads/:id (CL-969): one thread. It opens at its end; what is on the screen counts as read; under the newest message stands how far it got with the lead. */
import {
  Avatar, Button, Card, Field, FieldError, Icon, isSendChord, Linkified, LoadError, NO_ACTION, Notice, type ThreadMessageOut, type ThreadOut, Time, useEffect, usePageLayout, useParams, useRef, useSession, useState, useT,
} from "@crewhub/plugin-sdk/pages";
import { isMissing, isOff, useMarkRead, useThread, useWriteThread } from "./api";
import { Details, Frame, messageField, OutsideNote, useFailure, useMessage } from "./parts";

function MessageItem({ m, under }: Readonly<{ m: ThreadMessageOut; under?: string }>) {
  const { t } = useT();
  const [open, setOpen] = useState(false);
  const { kind, displayName } = m.author;
  return (
    <li data-testid="thread-message-row" data-number={m.number}>
      <article className="comment" data-actor={kind === "agent" ? "agent" : "person"} data-outside={m.outside ? "" : undefined} aria-label={displayName}>
        <Avatar kind={kind} name={displayName} />
        <div className="comment-main">
          <header className="comment-head">
            <span className="actor-name">{displayName}</span>
            {m.outside ? <span className="actor-tag">{t("tag.outside")}</span> : kind === "agent" ? <span className="actor-tag">{t("tag.agent")}</span> : null}
            <Time className="comment-time" iso={m.createdAt} />
          </header>
          <div className="comment-body">
            <p className="thread-text"><Linkified text={m.spoken} /></p>
            {open ? <p className="thread-text thread-longer"><Linkified text={m.longer} /></p> : null}
          </div>
          {m.longer ? <div className="comment-actions"><Button variant="ghost" aria-expanded={open} onClick={() => setOpen(!open)}>{t(open ? "details.hide" : "details.show")}</Button></div> : null}
          {under ? <p className="hint thread-way" data-testid="thread-way">{under}</p> : null}
        </div>
      </article>
    </li>
  );
}

/** How far the newest message got with the lead; nothing under a message of the lead itself. */
function useWay(thread: ThreadOut | undefined): string | undefined {
  const { t } = useT();
  if (!thread || thread.lastAuthor.id === thread.lead.id) return undefined;
  const name = thread.lead.displayName;
  if (thread.leadReadTo >= thread.messages) return t("way.read", { name });
  return t(thread.leadTold ? "way.told" : "way.not", { name });
}

function Send({ thread }: Readonly<{ thread: ThreadOut }>) {
  const { t } = useT();
  const m = useMessage();
  const write = useWriteThread(thread.id);
  const failure = useFailure(write.error);
  const send = () => { if (!m.empty && !write.isPending) write.mutate(m.body(), { onSuccess: m.clear }); };
  return (
    <div className="thread-send">
      {failure ? <FieldError role="alert">{failure}</FieldError> : null}
      <div className="thread-notes"><OutsideNote on={thread.outside} /> <p className="hint">{t("form.note")}</p> <Details m={m} /></div>
      <form className="chat-compose" onSubmit={(e) => { e.preventDefault(); send(); }}>
        <Field control="textarea" autoGrow rows={1} label={t("form.message")} hideLabel placeholder={t("form.message")} {...messageField(m)} onKeyDown={(e) => { if (isSendChord(e)) { e.preventDefault(); send(); } }} data-testid="thread-write" />
        <Button variant="accent" type="submit" disabled={m.empty || write.isPending} data-testid="thread-send">{t("form.send")}</Button>
      </form>
    </div>
  );
}

export function Messages({ id, slug, archived }: Readonly<{ id: string; slug: string; archived: boolean }>) {
  const { t } = useT();
  const phone = usePageLayout();
  const me = useSession().principal?.id;
  const query = useThread(id);
  const { mutate: mark } = useMarkRead(id);
  const thread = query.data?.pages[0]?.thread;
  const all = query.data ? [...query.data.pages].reverse().flatMap((p) => p.messages) : [];
  const last = all.at(-1)?.number ?? 0, first = all[0]?.number ?? 0;
  const way = useWay(thread);
  const [before, setBefore] = useState<number | null>(null); // where this reader was when the page opened: the line "New" stays there
  if (before === null && thread) setBefore(thread.readTo);
  const firstNew = before ? all.find((x) => x.number > before && x.author.id !== me)?.number : undefined;
  const end = useRef<HTMLDivElement>(null);
  const marked = useRef(0);
  const readTo = thread?.readTo ?? 0;
  const own = all.at(-1)?.author.id === me;
  const came = useRef(0);
  /* To the end when the page opens and after an own message; a new one of somebody else moves the page only for who was near the end already. */
  useEffect(() => {
    const near = (end.current?.getBoundingClientRect().top ?? 0) < window.innerHeight + 400;
    if (last > came.current && (came.current === 0 || own || near)) end.current?.scrollIntoView({ block: "end" });
    came.current = last;
  }, [last, own]);
  useEffect(() => {
    const seen = () => {
      const read = Math.max(readTo, marked.current);
      if (document.hidden || last <= read || first > read + 1) return; // older new ones are not here yet: "Show earlier messages" brings them
      marked.current = last;
      mark({ readFrom: first, readTo: last }, { onError: () => { marked.current = 0; } });
    };
    seen();
    document.addEventListener("visibilitychange", seen);
    return () => document.removeEventListener("visibilitychange", seen);
  }, [first, last, readTo, mark]);
  const list = `/p/${slug}/threads`;
  if (isMissing(query.error)) return <Notice title={t("missing.title")} text={t("missing.text")} way={{ label: t("back"), to: list }} alert={false} testId="thread-missing" />;
  return (
    <>
      <LoadError query={query} what={t("loadOne")} />
      {query.isPending ? <p className="phone-empty" role="status">{t("common.loading")}</p> : null}
      {thread ? (
        <>
          <header className="thread-head">
            <Button variant="ghost" size="sm" className="thread-back" to={list} icon={<Icon name="arrow-left" />}>{t("back")}</Button>
            <h2 className="thread-title">{thread.title}</h2>
            <p className="hint">{t(thread.messages === 1 ? "started.one" : "started.other", { name: thread.author.displayName, n: thread.messages })}</p>
          </header>
          {query.hasNextPage ? <Button size="sm" className="threads-more" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>{t("earlier")}</Button> : null}
          <ol className="thread" aria-label={t("messages")}>
            {all.flatMap((x) => [
              ...(x.number === firstNew ? [<li key="new" className="system-line" data-marker="" role="separator">{t("marker")}</li>] : []),
              <MessageItem key={x.number} m={x} under={x.number === last && last === thread.messages ? way : undefined} />,
            ])}
          </ol>
          {archived ? null : phone ? <Send thread={thread} /> : <Card className="thread-foot"><Send thread={thread} /></Card>}
          <div ref={end} className="thread-end" />
        </>
      ) : null}
    </>
  );
}

export default function ThreadPage() {
  const { slug = "", id = "" } = useParams();
  const query = useThread(id);
  return (
    <Frame slug={slug} testId="page-thread" end={NO_ACTION} error={isOff(query.error) ? query.error : null} page={query.data?.pages[0]?.thread.title}>
      {(archived) => <Messages key={id} id={id} slug={slug} archived={archived !== null} />}
    </Frame>
  );
}
