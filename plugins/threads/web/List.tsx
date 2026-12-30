/* /p/:slug/threads (CL-969): the project's threads, the open ones or the closed ones, the last active first, each with its last message and what is new for who looks; or the ones with the words that were typed. */
import { Avatar, Button, Card, Chip, Field, Icon, Link, LoadError, NO_ACTION, type ThreadOut, Time, useMemo, usePageLayout, useParams, useState, useT } from "@crewhub/plugin-sdk/pages";
import { isOff, useSearch, useThreads } from "./api";
import { Frame } from "./parts";

const WORDS_MAX = 100; // the server's own (`domain/thread_search.py`)

function Row({ thread, slug, found }: Readonly<{ thread: ThreadOut; slug: string; found: boolean }>) {
  const { t } = useT();
  const { displayName: name, kind } = thread.lastAuthor;
  const last = thread.lastErased ? t("row.erased", { name }) : t("row", { name, text: thread.lastSpoken });
  return (
    <li>
      <Link className="row-stack" to={`/p/${slug}/threads/${thread.id}`} data-testid="thread-row">
        <span className="lead"><Avatar kind={kind} name={name} /></span>
        <span className="row-stack-title">{thread.titleErased ? t("erased.title") : thread.title}</span>
        <span className="row-stack-meta">{found && thread.found ? (thread.found.outside ? t("row", { name: t("tag.outside"), text: thread.found.spoken }) : thread.found.spoken) : last}</span>
        <span className="trail thread-trail">
          <Time iso={thread.lastMessageAt} />
          {found && thread.closed ? <Chip>{t("closed")}</Chip> : null}
          {thread.unread > 0 ? <span className="badge badge-accent">{t("row.new", { n: thread.unread })}</span> : null}
        </span>
      </Link>
    </li>
  );
}

function Rows({ threads, slug, found = false }: Readonly<{ threads: ThreadOut[]; slug: string; found?: boolean }>) {
  const { t } = useT();
  const phone = usePageLayout();
  const rows = <ul className={phone ? "phone-list threads-list" : "list threads-list"} aria-label={t("page")}>{threads.map((x) => <Row key={x.id} thread={x} slug={slug} found={found} />)}</ul>;
  return threads.length === 0 ? null : phone ? rows : <Card>{rows}</Card>;
}

function Found({ slug, search }: Readonly<{ slug: string; search: ReturnType<typeof useSearch> }>) {
  const { t } = useT();
  const { query, settled } = search;
  const { data, error } = query;
  const said = error instanceof Error && error.message.startsWith("Search for") ? error.message : null;
  if (!settled || query.isPending) return <p className="phone-empty" role="status">{t("common.loading")}</p>;
  return (
    <>
      {said ? <p className="phone-empty" role="status">{said}</p> : <LoadError query={query} what={t("search.failed")} />}
      {data ? (
        <>
          {data.complete ? null : <p className="hint threads-part" role="status">{t("search.part")}</p>}
          <Rows threads={data.threads} slug={slug} found />
          <div className="threads-said" role="status">
            {data.threads.length === 0 ? <p className="empty-title">{t("search.none")}</p> : null}
            {data.more ? <p className="hint">{t("search.more")}</p> : null}
          </div>
        </>
      ) : null}
    </>
  );
}

export default function ThreadsPage() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const phone = usePageLayout();
  const [closed, setClosed] = useState(false);
  const [text, setText] = useState("");
  const list = useThreads(slug, closed);
  const other = useThreads(slug, true); // whether there are closed ones: without them this page says that there are no threads yet
  const search = useSearch(slug, text);
  const threads = list.data?.pages.flatMap((p) => p.threads) ?? [];
  const usable = list.isSuccess;
  const some = threads.length > 0 || (other.data?.pages[0]?.threads.length ?? 0) > 0;
  const to = `/p/${slug}/threads/new`;
  const plus = useMemo(() => <Button variant="primary" size="sm" iconOnly to={to} icon={<Icon name="plus" />} aria-label={t("new")} data-testid="thread-new" />, [t, to]);
  return (
    <Frame slug={slug} testId="page-threads" end={usable ? plus : NO_ACTION} error={list.error}>
      {(archived) => {
        const first = archived ? null : <Button variant="primary" to={to} icon={<Icon name="plus" />} data-testid="thread-new">{t("new")}</Button>;
        const empty = closed ? "empty.closed" : some ? "empty.open" : "empty";
        return (
          <>
            {some || closed ? (
              <div className="threads-head">
                {search.on ? null : (
                  <div className="segmented" role="group" aria-label={t("page")}>
                    {[false, true].map((x) => <Button key={String(x)} size="sm" variant="segmented" pressed={closed === x} onClick={() => setClosed(x)}>{t(x ? "closed" : "open")}</Button>)}
                  </div>
                )}
                <Field className="field-search" type="search" size="sm" label={t("search")} hideLabel placeholder={t("search")} value={text} maxLength={WORDS_MAX} onChange={(e) => setText(e.target.value)} data-testid="threads-search" />
                {phone ? null : first}
              </div>
            ) : null}
            {search.on ? <Found slug={slug} search={search} /> : (
              <>
                {isOff(list.error) ? null : <LoadError query={list} what={t("loadError")} />}
                {list.isPending ? <p className="phone-empty" role="status">{t("common.loading")}</p> : null}
                {usable && !other.isPending && threads.length === 0 ? <div className="empty"><p className="empty-title">{t(empty)}</p>{closed || (some && !phone) ? null : first}</div> : null}
                <Rows threads={threads} slug={slug} />
                {list.hasNextPage ? <Button className="threads-more" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>{t("more")}</Button> : null}
              </>
            )}
          </>
        );
      }}
    </Frame>
  );
}
