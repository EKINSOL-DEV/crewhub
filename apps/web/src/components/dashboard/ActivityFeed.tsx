/* Recent activity: GET /api/activity, newest first, grouped by day, filtered on the server (URL-synced) and paged by
   cursor. A row: who did what to which ticket (key and title), the project, the time, and one line of detail (a
   comment excerpt or the change). Live through the event stream. */
import { Fragment, type ReactNode } from "react";
import { Link } from "react-router-dom";
import type { ActivityChange, ActivityItem, Priority, Status } from "../../api/types";
import { I18N, useT } from "../../i18n";
import { useProjectsAuthed } from "../board/queries";
import { usePrincipals } from "../../api/principals";
import { Avatar } from "../Avatar";
import { dayKey, fillNodes } from "../board/format";
import { useSession } from "../../state/session";
import { Button, Card, Chip } from "../primitives";
import { ActivityFilters } from "./ActivityFilters";
import { hasActivityFilters, knownProjects, useActivityFilters } from "./filters";
import { useActivityFeed, useMarkActivitySeen } from "../../api/dashboard";
import "./dashboard.css";
import { formatDayHeading } from "../../lib/time";
import { Time } from "../Time";

/* The navigation-link pattern: the whole row is a single Link (no nested links); a row without a ticket is a plain div. */
function Row({ to, children }: { to: string | null; children: ReactNode }) {
  return to ? <Link className="feed-link" to={to}>{children}</Link> : <div className="feed-link">{children}</div>;
}

/* Watchdog rows: a stall event is the onset ("went quiet", or "needs attention"), or a reminder when it carries a nudge number. */
function watchdogVariant(e: ActivityItem): string | null {
  if (e.type !== "ticket.stalled") return null;
  if (typeof e.payload.nudge === "number" && e.payload.nudge > 0) return "ticket.reminded";
  return e.payload.reason === "attention" ? "ticket.stalledAttention" : null;
}

/* One feed row. A batch of archives or unarchives (one `batchId`, one actor) folds into a single row, kept at the place of its
   newest event; the rest of the batch is dropped from the list. The size is the payload's `batchSize` (the whole batch, also the
   part not loaded yet); without it the loaded count is shown, with a "+" while more pages may hold more of it. */
export interface FeedRow {
  item: ActivityItem;
  /** Events of the batch loaded so far. */
  count: number;
  /** The batch's real size, when the event carries it. */
  size: number | null;
  /** More events may exist beyond the loaded ones. */
  partial: boolean;
}

export function foldBatches(items: ActivityItem[], more = false): FeedRow[] {
  const rows: FeedRow[] = [];
  const batches = new Map<string, FeedRow>();
  for (const item of items) {
    const batchId = item.payload.batchId;
    const foldable = (item.type === "ticket.archived" || item.type === "ticket.unarchived") && typeof batchId === "string";
    const key = foldable ? `${item.type}|${item.actor.id}|${batchId}` : null;
    const existing = key ? batches.get(key) : undefined;
    if (existing) {
      existing.count += 1;
      continue;
    }
    const size = typeof item.payload.batchSize === "number" && item.payload.batchSize > 0 ? item.payload.batchSize : null;
    const row: FeedRow = { item, count: 1, size, partial: more && size === null };
    rows.push(row);
    if (key) batches.set(key, row);
  }
  return rows;
}

/* What the row says it is about: how many tickets (a number, or "13+"), 1 for an ordinary event. */
export const rowTotal = (r: FeedRow): number => (r.size !== null ? Math.max(r.size, r.count) : r.count);
const rowLabel = (r: FeedRow): string | number => (r.size === null && r.partial && r.count > 1 ? `${r.count}+` : rowTotal(r));

export function ActivityFeed() {
  const { t } = useT();
  const { principal } = useSession();
  const { filters: urlFilters, setFilters } = useActivityFilters();
  const projectList = useProjectsAuthed();
  const filters = knownProjects(urlFilters, projectList.data?.projects.map((p) => p.slug) ?? []);
  const feed = useActivityFeed(filters, projectList.isSuccess || urlFilters.project.length === 0);
  const names = new Map(usePrincipals().data?.principals.map((p) => [p.id, p.displayName]));
  const projects = new Map(projectList.data?.projects.map((p) => [p.slug, p.name]));
  const items = feed.data?.pages.flatMap((p) => p.items) ?? [];
  const rows = foldBatches(items, feed.hasNextPage);
  /* New = after the marker the server holds for this person (unknown marker: nothing is new). Never marked by opening
     the page: only the button moves it, to the highest seq loaded, so a row that arrives later stays new. */
  const seenSeq = principal?.activitySeenSeq ?? null;
  const isNew = (e: ActivityItem) => seenSeq !== null && e.seq > seenSeq;
  const newCount = rows.filter((r) => isNew(r.item)).length;
  const markSeen = useMarkActivitySeen();
  const nameOf = (id: string) => (id === principal?.id ? t("activity.you") : (names.get(id) ?? id));

  const label = (iso: string) => formatDayHeading(t, iso);

  /* The system's report rows say what wrote the report (a release, an automation, a scheduled task), not "the system". */
  const systemName = (e: ActivityItem): string => {
    const source = e.report && typeof e.payload.source === "string" ? e.payload.source : "";
    return ["release", "automation", "scheduled"].includes(source) ? t(`activity.report.by.${source}`) : t("activity.system");
  };
  const sentence = (e: ActivityItem, row: FeedRow): ReactNode => {
    const key = e.systemCode ? `activity.system.${e.systemCode}` : rowTotal(row) > 1 ? `activity.${e.type}Batch` : `activity.${watchdogVariant(e) ?? e.type}`;
    /* CL-769: a type the web has no words for (the server lists a new feed type before the web knows it) is a plain sentence, never the raw key. */
    const known = Object.hasOwn(I18N.en, key) ? key : "activity.unknown";
    return fillNodes(t(known, { n: rowLabel(row) }), {
      actor: <strong>{e.actor.kind === "system" ? systemName(e) : nameOf(e.actor.id)}</strong>,
      ticket: e.ticket ? <span className="feed-key">{e.ticket.key}</span> : "",
    });
  };

  /* One row, one link: a comment goes to the comment, a change to History, progress to Progress, the rest to the ticket. */
  const target = (e: ActivityItem, total: number): string | null => {
    /* CL-498: a report row goes to the report, a comment on it to the comment. */
    if (e.report && e.project) {
      const to = `/p/${e.project.slug}/reports/${e.report.number}`;
      return typeof e.payload.commentId === "string" ? `${to}#c-${e.payload.commentId}` : to;
    }
    if (!e.ticket) return null;
    /* A folded batch has no single ticket: it goes to the project's Archive. */
    if (total > 1 && e.project) return `/p/${e.project.slug}/archive`;
    const base = `/t/${e.ticket.key}`;
    const commentId = e.payload.commentId;
    if (e.type.startsWith("comment.") && typeof commentId === "string") return `${base}#c-${commentId}`;
    if (e.type === "ticket.updated" || e.type === "ticket.moved") return `${base}?tab=history`;
    if (e.type === "ticket.progress") return `${base}?tab=progress`;
    return base;
  };

  const value = (field: ActivityChange["field"], v: string | null): ReactNode => {
    if (v === null) return <span className="subtle">{t("activity.change.none")}</span>;
    if (field === "status" && v === "rejected") return <Chip.Status value="done" resolution="rejected" />; /* CL-89: Done, closed as won't do */
    if (field === "status") return <Chip.Status value={v as Status} />;
    if (field === "priority") return <Chip.Priority value={v as Priority} />;
    if (field === "kind") return t(`kind.${v}`);
    return v;
  };
  const fieldLabel: Record<ActivityChange["field"], string> = {
    status: t("activity.field.status"),
    priority: t("activity.field.priority"),
    assignee: t("activity.field.assignee"),
    waiting_on: t("activity.field.waiting_on"),
    title: t("activity.field.title"),
    kind: t("activity.field.kind"),
    project: t("activity.field.project"),
  };
  const detail = (e: ActivityItem): ReactNode => {
    if (e.change)
      return (
        <span className="feed-change">
          {e.change.field === "status" || e.change.field === "priority" ? null : <span className="subtle">{fieldLabel[e.change.field]}</span>}
          {value(e.change.field, e.change.previous)}
          <span aria-label={t("activity.change.to")}>→</span>
          {value(e.change.field, e.change.current)}
        </span>
      );
    return e.excerpt ? <span className="feed-excerpt">{e.excerpt}</span> : null;
  };

  let lastDay = "";
  return (
    <Card as="section" className="feed-card" aria-labelledby="activity-title">
      <Card.Header
        title={t("activity.title")}
        titleId="activity-title"
        action={
          seenSeq !== null ? (
            <span className="feed-new">
              <span className="feed-new-count" role="status" data-testid="feed-new-count">{newCount > 0 ? t("activity.new.count", { n: newCount }) : ""}</span>
              <Button size="sm" disabled={newCount === 0 || markSeen.isPending} onClick={() => markSeen.mutate({ seq: Math.max(...items.map((e) => e.seq)) })}>
                {t("activity.new.mark")}
              </Button>
            </span>
          ) : null
        }
      />
      {markSeen.isError ? <Card.State role="alert">{t("activity.new.markError")}</Card.State> : null}
      <ActivityFilters filters={filters} onChange={setFilters} />
      {feed.isPending && !feed.isError ? <Card.State role="status">{t("activity.loading")}</Card.State> : null}
      {feed.isError ? <Card.State role="alert">{t("activity.loadError")}</Card.State> : null}
      {feed.isSuccess && items.length === 0 ? <Card.State>{hasActivityFilters(filters) ? t("activity.emptyFiltered") : t("activity.empty")}</Card.State> : null}
      <ol className="feed feed-rich" data-testid="activity-feed">
        {rows.map((row) => {
          const e = row.item;
          const total = rowTotal(row);
          const day = dayKey(e.ts);
          const heading = day !== lastDay ? label(e.ts) : null;
          lastDay = day;
          const extra = detail(e);
          return (
            <Fragment key={e.seq}>
              {heading ? <li className="feed-day eyebrow">{heading}</li> : null}
              <li className="feed-item" data-type={e.type} data-new={isNew(e) ? "" : undefined}>
                <Row to={target(e, total)}>
                  <Avatar kind={e.actor.kind} name={nameOf(e.actor.id)} />
                  <div className="feed-body">
                    <p className="feed-text">
                      {sentence(e, row)}
                      {e.ticket && total === 1 ? <span className="feed-title"> {e.ticket.title}</span> : null}
                      {e.report ? <span className="feed-title"> {e.report.title}</span> : null}
                    </p>
                    {extra ? <p className="feed-detail">{extra}</p> : null}
                  </div>
                  <span className="feed-meta">
                    {e.project ? <span className="feed-project">{projects.get(e.project.slug) ?? e.project.key}</span> : null}
                    <Time className="feed-time" iso={e.ts} />
                  </span>
                </Row>
              </li>
            </Fragment>
          );
        })}
      </ol>
      {feed.hasNextPage ? (
        <div className="feed-more">
          <Button size="sm" disabled={feed.isFetchingNextPage} onClick={() => void feed.fetchNextPage()}>
            {t("activity.more")}
          </Button>
        </div>
      ) : null}
    </Card>
  );
}
