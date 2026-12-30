/* Waiting on you on a phone (CL-474 slice 2): two-line rows instead of the table, the projects as a scrolling segmented row with counts, and the priority
   filter in a sheet behind the app bar's filter button. The same hooks and the same URL-synced filters as the desktop page (components/waiting). A decision on a
   ticket happens on the ticket's own page: Back returns here and the list, kept fresh by the event stream, no longer holds it. */
import { useCallback, useMemo, useState, type MouseEvent } from "react";
import { PRIORITIES, type Priority } from "../../api/types";
import { useT } from "../../i18n";
import { LoadError } from "../../components/LoadError";
import { useProjectsAuthed } from "../../components/board/queries";
import { MiniIcon } from "../../components/board/icons";
import { useTicketContext, useWaiting } from "../../api/dashboard";
import { Button } from "../../components/primitives";
import { OwnerRequests } from "../../components/waiting/OwnerRequests";
import { filterWaiting, hasWaitingFilters, knownProjects, useWaitingFilters } from "../../components/waiting/filters";
import { useAppBar } from "../appbar";
import { CardSheet, ChoiceList } from "../CardSheet";
import { TicketRow } from "./TicketRow";
import "../phone.css";
import { formatAgo } from "../../lib/time";

export default function WaitingPhone() {
  const { t } = useT();
  const waiting = useWaiting();
  const projectList = useProjectsAuthed();
  const names = new Map(projectList.data?.projects.map((p) => [p.slug, p.name]));
  const { filters: urlFilters, setFilters } = useWaitingFilters();
  const filters = projectList.isSuccess ? knownProjects(urlFilters, [...names.keys()]) : urlFilters;
  const all = waiting.data?.tickets ?? [];
  const shown = filterWaiting(all, filters);
  const context = new Map(useTicketContext(shown.map((k) => k.id)).data?.items.map((c) => [c.ticketId, c]));
  const [sheet, setSheet] = useState<HTMLElement | null>(null); // the element that opened the filters (the sheet gives it the focus back)
  const active = filters.priority.length;

  /* The projects that have a waiting ticket, with their counts (the priority filter applies to the counts, the project choice does not). */
  const byPriority = filterWaiting(all, { project: [], priority: filters.priority });
  const slugs = [...new Set(byPriority.map((k) => k.project.slug))];

  const open = useCallback((e: MouseEvent<HTMLElement>) => setSheet(e.currentTarget), []);
  const title = useMemo(() => <>{t("waitingPage.title")}<small>{t(shown.length === 1 ? "waitingPage.count.one" : "waitingPage.count.other", { n: shown.length })}</small></>, [t, shown.length]);
  const action = useMemo(
    () => <Button variant="ghost" size="sm" iconOnly pressed={active > 0} icon={<MiniIcon name="filter" />} aria-label={active ? t("mobile.filtersActive", { n: active }) : t("mobile.filters")} onClick={open} />,
    [t, active, open],
  );
  useAppBar({ title, action });

  const pickProject = (slug: string | null) => setFilters({ ...filters, project: slug === null || (filters.project.length === 1 && filters.project[0] === slug) ? [] : [slug] });
  const togglePriority = (p: Priority) => setFilters({ ...filters, priority: filters.priority.includes(p) ? filters.priority.filter((x) => x !== p) : [...filters.priority, p] });

  return (
    <main data-testid="page-waiting">
      <div className="phone-page">
        <OwnerRequests />
        {slugs.length > 1 ? (
          <div className="segmented-scroll" role="group" aria-label={t("waitingPage.filter.project")}>
            <Button variant="segmented" pressed={filters.project.length === 0} onClick={() => pickProject(null)}>{t("mobile.all")} <span className="n">{byPriority.length}</span></Button>
            {slugs.map((s) => (
              <Button key={s} variant="segmented" pressed={filters.project.length === 1 && filters.project[0] === s} onClick={() => pickProject(s)}>
                {names.get(s) ?? s} <span className="n">{byPriority.filter((k) => k.project.slug === s).length}</span>
              </Button>
            ))}
          </div>
        ) : null}
        {waiting.isPending ? <p className="phone-empty" role="status">{t("waitingPage.loading")}</p> : null}
        <LoadError query={waiting} what={t("waitingPage.loadError")} />
        {waiting.isSuccess && shown.length === 0 ? <p className="phone-empty">{all.length === 0 ? t("waitingPage.empty") : t("waitingPage.emptyFiltered")}</p> : null}
        {shown.length > 0 ? (
          <ul className="phone-list" aria-label={t("waitingPage.table")} data-testid="waiting-table">
            {shown.map((k) => {
              const ctx = context.get(k.id);
              const since = formatAgo(t, ctx?.waitingSince ?? k.updatedAt, { kind: "age" });
              return <TicketRow key={k.id} ticket={k} project={names.get(k.project.slug) ?? k.project.key} extra={[t("mobile.waitingSince", { time: since }), ctx && !ctx.lastComment && !ctx.question ? t("waitingPage.noComments").toLowerCase() : ""].filter(Boolean).join(" · ")} />;
            })}
          </ul>
        ) : null}
      </div>
      {sheet ? (
        <CardSheet
          title={t("mobile.filters")}
          onClose={() => setSheet(null)}
          opener={sheet}
          footer={<>
            <Button disabled={!hasWaitingFilters(filters)} onClick={() => setFilters({ project: [], priority: [] })}>{t("filter.clear")}</Button>
            <Button variant="primary" onClick={() => setSheet(null)}>{t("mobile.done")}</Button>
          </>}
        >
          <ChoiceList title={t("waitingPage.filter.priority")} choices={PRIORITIES.map((p) => ({ value: p, label: t(`priority.${p}`) }))} value={filters.priority} onPick={(p) => togglePriority(p as Priority)} />
        </CardSheet>
      ) : null}
    </main>
  );
}
