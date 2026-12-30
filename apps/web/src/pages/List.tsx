/* List view of a project: the board's filters, one table, older Done tickets included. The quick-action menu is there only
   once the project is known to be active; an archived project (CL-26) has a banner and none. */
import { Link, useParams } from "react-router-dom";
import { Avatar } from "../components/Avatar";
import { ArchivedBanner, ProjectLookupError, useProjectState } from "../components/board/ArchivedProject";
import { FilterBar } from "../components/board/FilterBar";
import { TicketListState } from "../components/board/TicketListState";
import { useTicketFilters } from "../components/board/filters";
import { useTicketList } from "../api/tickets";
import { askedMe } from "../components/board/questions";
import { useSession } from "../state/session";
import { Button, Card, Chip, useContextMenu } from "../components/primitives";
import { useRejectDialog } from "../components/ticket/RejectDialog";
import { TicketContextMenu } from "../components/ticket/TicketContextMenu";
import type { TicketSummary } from "../api/types";
import { SortTh } from "../components/table/SortTh";
import { useTableSort } from "../components/table/sort";
import { LIST_SORTS } from "../components/board/listSorts";
import { ProjectNotFound } from "../components/ProjectNotFound";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import { UnreadDot } from "../components/board/UnreadDot";
import ListPhone from "../mobile/pages/List";
import { ProjectTabs } from "../components/board/ProjectHeader";
import "../components/board/board.css";
import { Time } from "../components/Time";


function ListRow({ k, readOnly }: { k: TicketSummary; readOnly: boolean }) {
  const { t } = useT();
  const menu = useContextMenu();
  const reject = useRejectDialog();
  const { principal } = useSession();
  const mine = askedMe(k, principal?.id);
  const asked = (k.openQuestions ?? 0) > 0 && k.waitingOn !== null;
  const questions = !asked || !k.waitingOn ? "" : mine
    ? t(k.openQuestions === 1 ? "board.card.questionsYouOne" : "board.card.questionsYouMany", { n: k.openQuestions ?? 0 })
    : t(k.openQuestions === 1 ? "board.card.questionsOtherOne" : "board.card.questionsOtherMany", { n: k.openQuestions ?? 0, name: k.waitingOn.displayName });
  return (
    <tr data-key={k.key} data-rejected={k.resolution === "rejected" ? "" : undefined} data-questions={mine ? "" : undefined} {...(readOnly ? {} : menu.bind)}>
      <td><Chip.Priority value={k.priority} bare /></td>
      <td className="list-key">{k.key}{k.unread ? <> <UnreadDot /></> : null}</td>
      <td className="list-title">
        <Link to={`/t/${k.key}`}>{k.title}</Link>
        {asked ? <> <Chip.Questions mine={mine} title={t("board.card.questionsHint")}>{questions}</Chip.Questions></> : null}
        {menu.at && !readOnly ? <TicketContextMenu target={{ ...k, slug: k.project.slug }} at={menu.at} onClose={menu.onClose} onReject={reject.ask} /> : null}
        {reject.dialog}
      </td>
      <td><span className="chip-row"><Chip.Status value={k.status} resolution={k.resolution} />{k.pluginStatus ? <Chip.Label tone={k.pluginStatus.color}>{k.pluginStatus.title}</Chip.Label> : null}</span></td>
      <td>{k.assignee ? <Avatar kind={k.assignee.kind} name={k.assignee.displayName} /> : null}</td>
      <td><span className="chip-row">{k.labels.map((l) => <Chip.Label key={l.id} tone={l.color}>{l.name}</Chip.Label>)}</span></td>
      <td className="row-meta"><Time iso={k.updatedAt} /></td>
    </tr>
  );
}

/* CL-474: under 40rem the phone view (src/mobile) shows the rows; the desktop one below is unchanged. The layout is picked once, when the page mounts. */
export default function ListPage() {
  return usePageLayout() ? <ListPhone /> : <DesktopList />;
}

function DesktopList() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const { filters, setFilters, search } = useTicketFilters();
  const project = useProjectState(slug);
  const { sort, toggle } = useTableSort(LIST_SORTS);
  const list = useTicketList(slug, filters, sort);
  const tickets = list.data?.pages.flatMap((p) => p.tickets) ?? [];
  const missing = project.state === "missing";
  const readOnly = project.state !== "active";

  return (
    <main data-testid="page-list">
      <div className="page">
        {missing ? (
          <ProjectNotFound />
        ) : project.state === "error" ? (
          <ProjectLookupError onRetry={project.retry} />
        ) : (
          <>
            <ProjectTabs slug={slug} search={search} current="list" archived={project.archived} />
            {project.archived ? <ArchivedBanner project={project.archived} /> : null}
            <FilterBar slug={slug} filters={filters} onChange={setFilters} count={list.data ? tickets.length : null} more={list.hasNextPage} />
            <Card className="table-wrap">
              <table className="table" aria-label={t("list.table")} data-readonly={readOnly ? "" : undefined}>
                <thead>
                  <tr>
                    <SortTh col="priority" sort={sort} onSort={toggle} className="list-priority"><span className="sr-only">{t("list.col.priority")}</span></SortTh>
                    <SortTh col="key" sort={sort} onSort={toggle}>{t("list.col.key")}</SortTh>
                    <SortTh col="title" sort={sort} onSort={toggle}>{t("list.col.title")}</SortTh>
                    <SortTh col="status" sort={sort} onSort={toggle}>{t("list.col.status")}</SortTh>
                    <SortTh col="assignee" sort={sort} onSort={toggle}>{t("list.col.assignee")}</SortTh>
                    <th>{t("list.col.labels")}</th>
                    <SortTh col="updated" sort={sort} onSort={toggle}>{t("list.col.updated")}</SortTh>
                  </tr>
                </thead>
                <tbody>
                  {tickets.map((k) => (
                    <ListRow key={k.id} k={k} readOnly={readOnly} />
                  ))}
                </tbody>
              </table>
              <TicketListState list={list} />
              {list.isSuccess && tickets.length === 0 ? <Card.State>{t("list.empty")}</Card.State> : null}
            </Card>
            {list.hasNextPage && !list.isFetchNextPageError ? (
              <div className="list-more">
                <Button size="sm" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
                  {t("list.more")}
                </Button>
              </div>
            ) : null}
          </>
        )}
      </div>
    </main>
  );
}
