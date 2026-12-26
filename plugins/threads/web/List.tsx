/* /p/:slug/threads (CL-969): the project's threads, the last active first, each with its last message and what is new for who looks. */
import { Avatar, Button, Card, Icon, Link, LoadError, NO_ACTION, type ThreadOut, Time, useMemo, usePageLayout, useParams, useT } from "@crewhub/plugin-sdk/pages";
import { isOff, useThreads } from "./api";
import { Frame } from "./parts";

function Row({ thread, slug }: Readonly<{ thread: ThreadOut; slug: string }>) {
  const { t } = useT();
  return (
    <li>
      <Link className="row-stack" to={`/p/${slug}/threads/${thread.id}`} data-testid="thread-row">
        <span className="lead"><Avatar kind={thread.lastAuthor.kind} name={thread.lastAuthor.displayName} /></span>
        <span className="row-stack-title">{thread.title}</span>
        <span className="row-stack-meta">{t("row", { name: thread.lastAuthor.displayName, text: thread.lastSpoken })}</span>
        <span className="trail thread-trail">
          <Time iso={thread.lastMessageAt} />
          {thread.unread > 0 ? <span className="badge badge-accent">{t("row.new", { n: thread.unread })}</span> : null}
        </span>
      </Link>
    </li>
  );
}

export default function ThreadsPage() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const phone = usePageLayout();
  const list = useThreads(slug);
  const threads = list.data?.pages.flatMap((p) => p.threads) ?? [];
  const usable = list.isSuccess;
  const to = `/p/${slug}/threads/new`;
  const plus = useMemo(() => <Button variant="primary" size="sm" iconOnly to={to} icon={<Icon name="plus" />} aria-label={t("new")} data-testid="thread-new" />, [t, to]);
  return (
    <Frame slug={slug} testId="page-threads" end={usable ? plus : NO_ACTION} error={list.error}>
      {(archived) => {
        const rows = <ul className={phone ? "phone-list threads-list" : "list threads-list"} aria-label={t("page")}>{threads.map((x) => <Row key={x.id} thread={x} slug={slug} />)}</ul>;
        const first = archived ? null : <Button variant="primary" to={to} icon={<Icon name="plus" />} data-testid="thread-new">{t("new")}</Button>;
        return (
          <>
            {isOff(list.error) ? null : <LoadError query={list} what={t("loadError")} />}
            {list.isPending ? <p className="phone-empty" role="status">{t("common.loading")}</p> : null}
            {usable && !phone && threads.length > 0 ? <div className="threads-head">{first}</div> : null}
            {usable && threads.length === 0 ? <div className="empty"><p className="empty-title">{t("empty")}</p>{first}</div> : null}
            {threads.length > 0 ? (phone ? rows : <Card>{rows}</Card>) : null}
            {list.hasNextPage ? <Button className="threads-more" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>{t("more")}</Button> : null}
          </>
        );
      }}
    </Frame>
  );
}
