/* The Waiting on you page body: filters (project, priority) and one table of the open tickets waiting on me, sortable by its column headers (CL-275). Per row:
   priority, key and title with the question asked of me under it (else the last comment), project, who is waiting and since when. */
import { Link } from "react-router-dom";
import { PRIORITIES, type Priority, type TicketContext, type TicketSummary } from "../../api/types";
import { useT } from "../../i18n";
import { LoadError } from "../LoadError";
import { Avatar } from "../Avatar";
import { MiniIcon } from "../board/icons";
import { useProjectsAuthed } from "../board/queries";
import { useTicketContext, useWaiting } from "../../api/dashboard";
import { Button, Card, Chip, Menu, type MenuItem } from "../primitives";
import { byNumber, byText, byTicketKey, byTime, sortRows, useTableSort, type Compare } from "../table/sort";
import { SortTh } from "../table/SortTh";
import { EMPTY_WAITING_FILTERS, filterWaiting, hasWaitingFilters, knownProjects, useWaitingFilters, type WaitingFilters } from "./filters";
import "./waiting.css";
import { Time } from "../Time";

/* The columns a header sorts by (CL-275). SINCE is the time itself, never the text ("8d"); TICKET is the key (CL-9 before CL-10); WAITING the display name of who waits;
   the priority icon column by priority (urgent first when ascending). The sort lives in the URL (`?sort=&dir=`), beside the filters. */
const SORTS = ["priority", "ticket", "project", "waiting", "since"] as const;
type SortCol = (typeof SORTS)[number];
const PRIORITY_RANK: Record<Priority, number> = { urgent: 0, high: 1, normal: 2, low: 3 };

interface WaitingRow {
  ticket: TicketSummary;
  ctx: TicketContext | undefined;
  project: string;
  who: string | undefined;
  since: string;
}
const COMPARE: Record<SortCol, Compare<WaitingRow>> = {
  priority: byNumber((r) => PRIORITY_RANK[r.ticket.priority]),
  ticket: byTicketKey((r) => r.ticket.key),
  project: byText((r) => r.project),
  waiting: byText((r) => r.who),
  since: byTime((r) => r.since),
};

const toggle = <T extends string>(list: T[], v: T): T[] => (list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);

function FilterMenu({ name, options, selected, onToggle }: { name: string; options: { value: string; label: string }[]; selected: string[]; onToggle: (v: string) => void }) {
  const items: MenuItem[] = options.map((o) => ({ value: o.value, label: o.label, checked: selected.includes(o.value), onSelect: () => onToggle(o.value) }));
  return (
    <Menu trigger="filter" multiple name={name} icon={<MiniIcon name="filter" size="sm" />} count={selected.length} items={items} />
  );
}

function Filters({ filters, onChange, count }: { filters: WaitingFilters; onChange: (f: WaitingFilters) => void; count: number | null }) {
  const { t } = useT();
  const projects = useProjectsAuthed().data?.projects ?? [];
  return (
    <div className="filter-bar" role="group" aria-label={t("waitingPage.filters")}>
      <FilterMenu
        name={t("waitingPage.filter.project")}
        options={projects.map((p) => ({ value: p.slug, label: p.name }))}
        selected={filters.project}
        onToggle={(v) => onChange({ ...filters, project: toggle(filters.project, v) })}
      />
      <FilterMenu
        name={t("waitingPage.filter.priority")}
        options={PRIORITIES.map((p) => ({ value: p, label: t(`priority.${p}`) }))}
        selected={filters.priority}
        onToggle={(v) => onChange({ ...filters, priority: toggle(filters.priority, v as Priority) })}
      />
      {hasWaitingFilters(filters) ? (
        <Button variant="ghost" size="sm" onClick={() => onChange(EMPTY_WAITING_FILTERS)}>
          {t("filter.clear")}
        </Button>
      ) : null}
      <p className="filter-count" aria-live="polite">{count === null ? "" : t(count === 1 ? "waitingPage.count.one" : "waitingPage.count.other", { n: count })}</p>
    </div>
  );
}

export function WaitingTable() {
  const { t } = useT();
  const waiting = useWaiting();
  const projectList = useProjectsAuthed();
  const projects = new Map(projectList.data?.projects.map((p) => [p.slug, p.name]));
  const { filters: urlFilters, setFilters } = useWaitingFilters();
  const filters = projectList.isSuccess ? knownProjects(urlFilters, [...projects.keys()]) : urlFilters;
  const all = waiting.data?.tickets ?? [];
  const shown = filterWaiting(all, filters);
  const context = new Map<string, TicketContext>(useTicketContext(shown.map((k) => k.id)).data?.items.map((c) => [c.ticketId, c]));
  const { sort, toggle: sortBy } = useTableSort(SORTS);
  /* Who waits and since when, as the row shows them: whoever set "waiting on you" (a ticket created that way has no such change: its assignee). */
  const rows: WaitingRow[] = shown.map((k) => {
    const ctx = context.get(k.id);
    return { ticket: k, ctx, project: projects.get(k.project.slug) ?? k.project.key, who: (ctx?.waitingBy ?? k.assignee)?.displayName, since: ctx?.waitingSince ?? k.updatedAt };
  });
  const ordered = sortRows(rows, sort, COMPARE);

  return (
    <>
      <Filters filters={filters} onChange={setFilters} count={waiting.isSuccess ? shown.length : null} />
      <Card className="table-wrap">
        {waiting.isPending ? <Card.State role="status">{t("waitingPage.loading")}</Card.State> : null}
        <LoadError query={waiting} what={t("waitingPage.loadError")} />
        {waiting.isSuccess && shown.length === 0 ? <Card.State>{all.length === 0 ? t("waitingPage.empty") : t("waitingPage.emptyFiltered")}</Card.State> : null}
        {shown.length > 0 ? (
          <table className="table waiting-table" aria-label={t("waitingPage.table")} data-testid="waiting-table">
            <thead>
              <tr>
                <SortTh col="priority" sort={sort} onSort={sortBy} className="waiting-priority"><span className="sr-only">{t("waitingPage.col.priority")}</span></SortTh>
                <SortTh col="ticket" sort={sort} onSort={sortBy}>{t("waitingPage.col.ticket")}</SortTh>
                <SortTh col="project" sort={sort} onSort={sortBy} className="waiting-project">{t("waitingPage.col.project")}</SortTh>
                <SortTh col="waiting" sort={sort} onSort={sortBy}>{t("waitingPage.col.waiting")}</SortTh>
                <SortTh col="since" sort={sort} onSort={sortBy} className="waiting-since">{t("waitingPage.col.since")}</SortTh>
              </tr>
            </thead>
            <tbody>
              {ordered.map((r) => (
                <Row key={r.ticket.id} ticket={r.ticket} ctx={r.ctx} project={r.project} />
              ))}
            </tbody>
          </table>
        ) : null}
      </Card>
    </>
  );
}

function Row({ ticket: k, ctx, project }: { ticket: TicketSummary; ctx: TicketContext | undefined; project: string }) {
  const { t } = useT();
  /* Who waits: whoever set "waiting on you"; a ticket created that way has no such change, so its assignee. */
  const who = ctx?.waitingBy ?? k.assignee;
  const since = ctx?.waitingSince ?? k.updatedAt;
  const last = ctx?.lastComment;
  const question = ctx?.question;
  return (
    <tr data-key={k.key}>
      <td className="waiting-priority"><Chip.Priority value={k.priority} bare /></td>
      <td className="waiting-ticket">
        <Link className="waiting-link" to={`/t/${k.key}`}>
          <span className="list-key">{k.key}</span> <span className="waiting-title">{k.title}</span>
        </Link>
        {question ? (
          <span className="waiting-comment waiting-question" data-testid="waiting-question" title={question.text}>
            {t("waitingPage.asks", { author: question.by.displayName, text: question.text })}
          </span>
        ) : (
          <span className="waiting-comment subtle">
            {last ? (last.excerpt ? t("waitingPage.lastComment", { author: last.author.displayName, excerpt: last.excerpt }) : last.author.displayName) : ctx ? t("waitingPage.noComments") : ""}
          </span>
        )}
      </td>
      <td className="waiting-project">{project}</td>
      <td>
        <span className="waiting-who">
          {who ? <Avatar kind={who.kind} name={who.displayName} /> : null}
          <span className="actor-name">{who?.displayName ?? t("waitingPage.someone")}</span>
        </span>
      </td>
      <td className="row-meta waiting-since"><Time iso={since} kind="age" /></td>
    </tr>
  );
}
