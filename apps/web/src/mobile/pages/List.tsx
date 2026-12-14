/* The project list on a phone (CL-474 slice 6): the same two-line rows as the board and Home, every status, newest page first as the server sorts it; the
   sort is one group of the filter sheet. The same hooks as the desktop list (useTicketList, the URL-synced filters and sort). The desktop's quick-action
   menu is a right click; on a phone a row opens its ticket, where the actions are. */
import { useMemo, useState } from "react";
import { useParams, useSearchParams } from "react-router-dom";
import { ArchivedBanner, ProjectLookupError, useProjectState } from "../../components/board/ArchivedProject";
import { useTicketFilters } from "../../components/board/filters";
import { useTicketList } from "../../api/tickets";
import { TicketListState } from "../../components/board/TicketListState";
import { parseSort } from "../../components/table/sort";
import { Button } from "../../components/primitives";
import { ProjectNotFound } from "../../components/ProjectNotFound";
import { useT } from "../../i18n";
import { LIST_SORTS } from "../../components/board/listSorts";
import { FilterSheet } from "../FilterSheet";
import { useProjectBar } from "../projectBar";
import { TicketRow } from "./TicketRow";
import "../phone.css";
import "./projectphone.css";
import { formatAgo } from "../../lib/time";

export default function ListPhone() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const { filters, setFilters, search } = useTicketFilters();
  const [params, setParams] = useSearchParams();
  const sort = useMemo(() => parseSort(params, LIST_SORTS), [params]);
  const project = useProjectState(slug);
  const list = useTicketList(slug, filters, sort);
  const tickets = list.data?.pages.flatMap((p) => p.tickets) ?? [];
  const [opener, setOpener] = useState<HTMLElement | null>(null);
  const on = filters.assignee.length + filters.label.length + filters.priority.length + filters.kind.length + filters.state.length + filters.milestone.length + filters.resolution.length + (filters.subtasks ? 1 : 0) + (filters.q ? 1 : 0);
  useProjectBar({ slug, current: "list", archived: project.archived, search, filtersOn: on, onFilters: setOpener });

  if (project.state === "missing")
    return (
      <main data-testid="page-list">
        <ProjectNotFound />
      </main>
    );
  if (project.state === "error")
    return (
      <main data-testid="page-list">
        <ProjectLookupError onRetry={project.retry} />
      </main>
    );
  /* Sort: "" is the server's own order; each column sorts the way a first click on its desktop header does (Updated: newest first). */
  const sortChoices = [{ value: "", label: t("mobile.sort.default") }, ...LIST_SORTS.map((c) => ({ value: c, label: t(`list.col.${c}`) }))];
  const pickSort = (v: string) =>
    setParams(
      (cur) => {
        const next = new URLSearchParams(cur);
        next.delete("sort");
        next.delete("dir");
        if (v) {
          next.set("sort", v);
          next.set("dir", v === "updated" ? "desc" : "asc");
        }
        return next;
      },
      { replace: true },
    );
  return (
    <main data-testid="page-list">
      <div className="phone-page phone-project">
        {project.archived ? <ArchivedBanner project={project.archived} /> : null}
        <TicketListState list={list} className="phone-empty" />
        {list.isSuccess && tickets.length === 0 ? <p className="phone-empty">{t("list.empty")}</p> : null}
        {tickets.length > 0 ? (
          <ul className="phone-list" aria-label={t("list.table")} data-testid="list-rows">
            {tickets.map((k) => (
              <TicketRow key={k.id} ticket={k} project={k.assignee?.displayName ?? t("filter.unassigned").toLowerCase()} extra={formatAgo(t, k.updatedAt)} />
            ))}
          </ul>
        ) : null}
        {list.hasNextPage && !list.isFetchNextPageError ? (
          <div className="phone-more">
            <Button disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>{t("list.more")}</Button>
          </div>
        ) : null}
      </div>
      {opener ? (
        <FilterSheet
          slug={slug}
          filters={filters}
          onChange={setFilters}
          onClose={() => setOpener(null)}
          opener={opener}
          sort={{ choices: sortChoices, value: sort?.col ?? "", onPick: pickSort }}
        />
      ) : null}
    </main>
  );
}
