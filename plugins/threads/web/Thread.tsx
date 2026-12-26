/* /p/:slug/threads/:id (CL-969): one thread. It opens at the first new message; what has been on the screen counts as read; under the newest message stands how far it got with the lead. */
import {
  ApiError, Avatar, Button, Card, Field, FieldError, formatDay, Icon, isSendChord, Linkified, LoadError, NO_ACTION, Notice, type ThreadMessageOut, type ThreadOut, TicketKeyChips, Time, useEffect, useLayoutEffect, usePageLayout, useParams, useRef, useSession, useState, useT, useToast,
} from "@crewhub/plugin-sdk/pages";
import { isMissing, isOff, useCloseThread, useMarkRead, useThread, useWriteThread } from "./api";
import { EraseMenu, ErasedLine } from "./Erase";
import { Details, Frame, messageField, OutsideNote, useFailure, useMessage } from "./parts";

function MessageItem({ m, own, under, eraseIn }: Readonly<{ m: ThreadMessageOut; own: boolean; under?: string; eraseIn?: string }>) {
  const { t } = useT();
  const [open, setOpen] = useState(false);
  const { kind, displayName } = m.author;
  const self = useRef<HTMLElement>(null);
  return (
    <li data-testid="thread-message-row" data-number={m.number} data-own={own ? "" : undefined}>
      <article ref={self} tabIndex={-1} className="comment" data-actor={kind === "agent" ? "agent" : "person"} data-outside={m.outside ? "" : undefined} aria-label={displayName}>
        <Avatar kind={kind} name={displayName} />
        <div className="comment-main">
          <header className="comment-head">
            <span className="actor-name">{displayName}</span>
            {m.outside ? <span className="actor-tag">{t("tag.outside")}</span> : kind === "agent" ? <span className="actor-tag">{t("tag.agent")}</span> : null}
            <Time className="comment-time" iso={m.createdAt} />
            {eraseIn ? <EraseMenu id={eraseIn} number={m.number} of={displayName} back={self} /> : null}
          </header>
          <div className="comment-body">
            {m.erased ? <ErasedLine erased={m.erased} /> : <p className="thread-text"><Linkified text={m.spoken} /></p>}
            {open && m.longer ? <p className="thread-text thread-longer"><Linkified text={m.longer} /></p> : null}
            {m.erased ? null : <TicketKeyChips text={open ? `${m.spoken}\n${m.longer}` : m.spoken} className="thread-tickets" />}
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

/** Closing a thread and opening it again; `seen`: the last message that is here, null to open it. */
function useClose(id: string) {
  const { toast, toastError } = useToast();
  const { mutate, isPending } = useCloseThread(id);
  return { busy: isPending, close: (seen: number | null) => mutate(seen, { onError: (e) => (e instanceof ApiError && e.status === 409 ? toast(e.message) : toastError(e)) }) };
}

function Closed({ thread }: Readonly<{ thread: ThreadOut }>) {
  const { t, lang } = useT();
  const { busy, close } = useClose(thread.id);
  const { closed, canClose } = thread;
  return closed ? (
    <div className="thread-closed">
      <p className="hint" role="status">{t("closed.by", { name: closed.by.displayName, date: formatDay(closed.at, { lang }) })}</p>
      {canClose ? <Button size="sm" disabled={busy} onClick={() => close(null)} data-testid="thread-reopen">{t("reopen")}</Button> : null}
    </div>
  ) : null;
}

/** In a closed thread the field gives its place to who closed it; what somebody had typed by then stays, and can be sent when it is open again. */
function Send({ thread }: Readonly<{ thread: ThreadOut }>) {
  const { t } = useT();
  const m = useMessage();
  const write = useWriteThread(thread.id);
  const failure = useFailure(write.error);
  const closed = thread.closed !== null;
  const send = () => {
    if (m.empty || write.isPending || closed) return;
    const message = m.body();
    write.mutate(message, { onSuccess: () => m.clear(message) });
  };
  if (closed && m.empty && m.longer.trim() === "") return <div className="thread-send"><Closed thread={thread} /></div>;
  return (
    <div className="thread-send">
      <Closed thread={thread} />
      {failure ? <FieldError role="alert">{failure}</FieldError> : null}
      <div className="thread-notes"><OutsideNote on={thread.outside} /> <p className="hint">{t("form.note")}</p> <Details m={m} /></div>
      <form className="chat-compose" onSubmit={(e) => { e.preventDefault(); send(); }}>
        <Field control="textarea" autoGrow rows={1} label={t("form.message")} hideLabel placeholder={t("form.message")} {...messageField(m)} onKeyDown={(e) => { if (isSendChord(e)) { e.preventDefault(); send(); } }} data-testid="thread-write" />
        <Button variant="accent" type="submit" disabled={m.empty || write.isPending || closed} data-testid="thread-send">{t("form.send")}</Button>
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
  const { busy: closing, close } = useClose(id);
  const { hasNextPage, isFetchingNextPage, isFetchNextPageError, fetchNextPage } = query;
  const [before, setBefore] = useState<number | null>(null); // where this reader was when the page opened: the line "New" stays there
  if (before === null && thread && query.isFetchedAfterMount) setBefore(thread.unread > 0 ? thread.readTo : last); // nothing new: my own last ones do not count as new either
  const firstNew = before === null ? undefined : all.find((x) => x.number > before && x.author.id !== me)?.number;
  const title = useRef<HTMLHeadingElement>(null), end = useRef<HTMLDivElement>(null), messages = useRef<HTMLOListElement>(null);
  const seen = useRef(0), marked = useRef(0), came = useRef(0), earlier = useRef<{ number: number; top: number } | null>(null);
  const readTo = thread?.readTo ?? 0;
  const own = all.at(-1)?.author.id === me;
  const missing = first > (before ?? 0) + 1; // new ones from before the first one here
  useEffect(() => {
    if (before !== null && missing && hasNextPage && !isFetchingNextPage && !isFetchNextPageError) void fetchNextPage();
  }, [before, missing, hasNextPage, isFetchingNextPage, isFetchNextPageError, fetchNextPage]);
  /* The page opens at the first new message, or at the end when nothing is new. After that an own message goes to the end; one of somebody else moves the page only for who was near the end already. */
  useEffect(() => {
    if (before === null || last <= came.current || (missing && !isFetchNextPageError)) return;
    const near = (end.current?.getBoundingClientRect().top ?? 0) < window.innerHeight + 400;
    if (came.current === 0 && firstNew !== undefined) messages.current?.querySelector(`[data-number="${firstNew}"]`)?.scrollIntoView({ block: "start" });
    else if (came.current === 0 || own || near) end.current?.scrollIntoView({ block: "end" });
    came.current = last;
  }, [before, missing, isFetchNextPageError, last, own, firstNew]);
  /* Earlier messages come above this reader: the one that was the first stays where it was. */
  const top = () => (messages.current?.querySelector(`[data-number="${earlier.current?.number}"]`)?.getBoundingClientRect().top ?? 0) + window.scrollY;
  useLayoutEffect(() => {
    if (earlier.current && first < earlier.current.number) { window.scrollBy(0, top() - earlier.current.top); earlier.current = null; }
  });
  /* A browser may hold a message in its place too. Not while they load: together it would be done twice. */
  useEffect(() => {
    if (!isFetchingNextPage) return;
    const { style } = document.documentElement;
    style.overflowAnchor = "none";
    return () => { requestAnimationFrame(() => requestAnimationFrame(() => { style.overflowAnchor = ""; })); }; // loaded and drawn, failed, or the page left
  }, [isFetchingNextPage]);
  /* Read is what has been on the screen, above the field, one after the other: loaded is not seen, and a jump leaves what it skipped unread. */
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const send = () => {
      if (seen.current <= Math.max(readTo, marked.current, before ?? 0)) return;
      marked.current = seen.current;
      mark({ readFrom: first, readTo: seen.current }, { onError: () => { marked.current = 0; } });
    };
    const look = () => {
      seen.current = Math.max(seen.current, readTo, before ?? 0);
      const here = [...(messages.current?.querySelectorAll<HTMLElement>("[data-number]") ?? [])];
      for (const x of here) if (x.dataset.own !== undefined && Number(x.dataset.number) === seen.current + 1) seen.current += 1; // my own need no reading
      if (document.hidden || came.current === 0 || first > seen.current + 1) return;
      const bottom = Math.min(window.innerHeight, (archived ? null : end.current?.previousElementSibling)?.getBoundingClientRect().top ?? Infinity); // no field in an archived project
      const shown = here.filter((x) => { const at = x.getBoundingClientRect(); return at.bottom > 0 && at.top + 48 <= bottom; }).map((x) => Number(x.dataset.number));
      if (shown[0] !== undefined && shown[0] <= seen.current + 1) seen.current = Math.max(seen.current, shown.at(-1) ?? 0);
      clearTimeout(timer);
      timer = setTimeout(send, 300);
    };
    look();
    document.addEventListener("scroll", look, true); // the page itself, or the part of it that scrolls
    document.addEventListener("visibilitychange", look);
    window.addEventListener("resize", look);
    return () => { clearTimeout(timer); document.removeEventListener("scroll", look, true); document.removeEventListener("visibilitychange", look); window.removeEventListener("resize", look); };
  }, [before, first, last, readTo, mark, archived]);
  /* The field stands over the messages: how high it is tells the links and buttons in them how far they come up for the keyboard (threads.css), and when it grows (more lines, the details) at the end of the thread, the last message stays above it. */
  const there = thread !== undefined;
  useEffect(() => {
    const foot = archived ? null : end.current?.previousElementSibling; // an archived project has no field: there the messages themselves stand before the end
    if (!there || !foot || typeof ResizeObserver === "undefined") return;
    let high = foot.getBoundingClientRect().height;
    const growing = new ResizeObserver(() => {
      const at = foot.getBoundingClientRect(), more = at.height - high, bottom = messages.current?.lastElementChild?.getBoundingClientRect().bottom ?? 0;
      high = at.height;
      messages.current?.style.setProperty("--thread-field", `${high}px`);
      if (more > 0 && bottom > at.top && bottom <= at.top + more) end.current?.scrollIntoView({ block: "end" });
    });
    growing.observe(foot);
    return () => growing.disconnect();
  }, [there, archived]);
  const list = `/p/${slug}/threads`;
  /* In the line "New", or at the top when all of it is new. Up to the last one that is here: one that comes in meanwhile stays unread. */
  const readAll = firstNew !== undefined && (thread?.unread ?? 0) > 0 ? <Button size="sm" onClick={() => mark({ readFrom: 1, readTo: last })} data-testid="thread-read-all">{t("read.all")}</Button> : null;
  if (isMissing(query.error)) return <Notice title={t("missing.title")} text={t("missing.text")} way={{ label: t("back"), to: list }} alert={false} testId="thread-missing" />;
  return (
    <>
      <LoadError query={query} what={t("loadOne")} />
      {query.isPending ? <p className="phone-empty" role="status">{t("common.loading")}</p> : null}
      {thread ? (
        <>
          <header className="thread-head">
            <Button variant="ghost" size="sm" className="thread-back" to={list} icon={<Icon name="arrow-left" />}>{t("back")}</Button>
            <h2 ref={title} tabIndex={-1} className="thread-title">{thread.titleErased ? t("erased.title") : thread.title}</h2>
            {thread.titleErased ? <ErasedLine erased={thread.titleErased} title /> : null}
            <p className="hint">{t(thread.messages === 1 ? "started.one" : "started.other", { name: thread.author.displayName, n: thread.messages })}</p>
            {(thread.canClose && !thread.closed) || (thread.canErase && !thread.titleErased) || (firstNew === 1 && readAll) ? (
              <div className="cluster thread-acts">
                {thread.canClose && !thread.closed ? <Button size="sm" disabled={closing} onClick={() => close(last)} data-testid="thread-close">{t("close")}</Button> : null}
                {firstNew === 1 ? readAll : null}
                {thread.canErase && !thread.titleErased ? <EraseMenu id={id} number={null} of={thread.title} back={title} /> : null}
              </div>
            ) : null}
          </header>
          {query.hasNextPage ? <Button size="sm" className="threads-more" disabled={query.isFetchingNextPage} onClick={() => { earlier.current = { number: first, top: 0 }; earlier.current.top = top(); void query.fetchNextPage(); }}>{t("earlier")}</Button> : null}
          <ol ref={messages} className="thread" aria-label={t("messages")}>
            {all.flatMap((x) => [
              ...(x.number === firstNew && firstNew > 1 ? [<li key="new" className="system-line" data-marker="" role="separator">{t("marker")}</li>] : []),
              ...(x.number === firstNew && firstNew > 1 && readAll ? [<li key="all" className="thread-all">{readAll}</li>] : []),
              <MessageItem eraseIn={thread.canErase && !x.erased ? id : undefined} own={x.author.id === me} key={x.number} m={x} under={x.number === last && last === thread.messages ? way : undefined} />,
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
  const { t } = useT();
  const query = useThread(id);
  const thread = query.data?.pages[0]?.thread;
  const page = thread?.titleErased ? t("erased.title") : thread?.title;
  return (
    <Frame slug={slug} testId="page-thread" end={NO_ACTION} error={isOff(query.error) ? query.error : null} page={page}>
      {(archived) => <Messages key={id} id={id} slug={slug} archived={archived !== null} />}
    </Frame>
  );
}
