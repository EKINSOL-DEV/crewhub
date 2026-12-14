/* /p/:slug/archive (CL-21): the archived tickets of a project, newest archive first. Filters (text, kind, release,
   assignee) live in the URL; "Load more" pages by cursor. A row's Unarchive puts the ticket back at the top of Done. */
import { useSearchParams, Link, useParams } from "react-router-dom";
import { useMemo } from "react";
import { KINDS, type ArchivedTicket, type Kind, type ReleaseRef } from "../api/types";
import { Avatar } from "../components/Avatar";
import { EMPTY_FILTERS, filtersQuery, useTicketFilters } from "../components/board/filters";
import { MiniIcon } from "../components/board/icons";
import { Icon } from "../components/Icon";
import { ProjectTabs } from "../components/board/ProjectHeader";
import { useArchiveActions, useProjectsAuthed } from "../components/board/queries";
import { usePrincipals } from "../api/principals";
import { useArchive } from "../api/archive";
import { releaseShort } from "../components/board/release";
import { releasePagePath } from "../components/releases/format";
import { Button, Card, Chip, Field, Menu, type MenuItem } from "../components/primitives";
import { SortTh } from "../components/table/SortTh";
import { sortQuery, useTableSort } from "../components/table/sort";
import { ARCHIVE_SORTS } from "../components/board/archiveSorts";
import { ProjectNotFound } from "../components/ProjectNotFound";
import { LoadError } from "../components/LoadError";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import ArchivePhone from "../mobile/pages/Archive";
import { useEffect, useRef, useState } from "react";
import "../components/board/archive.css";
import "../components/board/board.css";
import { Time } from "../components/Time";

const TEXT_DEBOUNCE_MS = 250;
const RELEASE_RE = /^(none|rl_[0-9A-Z]{12})$/;

function Row({ k, slug, onUnarchive }: { k: ArchivedTicket; slug: string; onUnarchive: (row: HTMLElement) => void }) {
  const { t } = useT();
  const actions = useArchiveActions();
  return (
    <tr data-key={k.key}>
      <td className="list-key">{k.key}</td>
      <td className="list-title"><Link to={`/t/${k.key}`}>{k.title}</Link></td>
      <td>{t(`kind.${k.kind}`)}</td>
      <td className="archive-date">{k.closedAt ? <Time iso={k.closedAt} /> : t("archive.none")}</td>
      <td className="archive-date"><Time iso={k.archivedAt} /></td>
      <td>
        {k.release ? (
          <Chip.Link type="release" to={releasePagePath(slug, k.release.id)} linkKey={releaseShort(t, k.release)} />
        ) : (
          <>
            <span className="muted" aria-hidden="true">{t("archive.none")}</span>
            <span className="sr-only">{t("archive.filter.releaseNone")}</span>
          </>
        )}
      </td>
      <td className="archive-actions">
        <Button
          variant="ghost"
          size="sm"
          disabled={actions.pending}
          aria-label={t("archive.unarchive.label", { key: k.key })}
          onClick={(e) => {
            onUnarchive(e.currentTarget.closest("tr")!);
            actions.unarchive({ id: k.id, key: k.key, slug, version: k.version, closedAt: k.closedAt });
          }}
        >
          {t("archive.unarchive")}
        </Button>
      </td>
    </tr>
  );
}


/* CL-474: under 40rem the phone view (src/mobile) shows the archive as rows; the desktop table below is unchanged. */
export default function ArchivePage() {
  return usePageLayout() ? <ArchivePhone /> : <DesktopArchive />;
}

function DesktopArchive() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const { filters, setFilters } = useTicketFilters();
  const release = RELEASE_RE.test(params.get("release") ?? "") ? params.get("release")! : "";
  const projects = useProjectsAuthed();
  const principals = usePrincipals().data?.principals ?? [];
  const { sort, toggle: toggleSort } = useTableSort(ARCHIVE_SORTS);
  const qs = useMemo(() => {
    const q = new URLSearchParams(filtersQuery({ ...EMPTY_FILTERS, q: filters.q, kind: filters.kind, assignee: filters.assignee }));
    if (release) q.set("release", release);
    return [q.toString(), sortQuery(sort)].filter(Boolean).join("&");
  }, [filters.q, filters.kind, filters.assignee, release, sort]);
  const list = useArchive(slug, qs);
  const tickets = list.data?.pages.flatMap((p) => p.tickets) ?? [];
  const missing = projects.isSuccess && !projects.data.projects.some((p) => p.slug === slug);
  const active = filters.q !== "" || filters.kind.length > 0 || filters.assignee.length > 0 || release !== "";

  /* The releases to pick from are the ones seen on archived tickets so far (the releases list has its own tab later). */
  const seen = useMemo(() => {
    const map = new Map<string, ReleaseRef>();
    for (const k of tickets) if (k.release) map.set(k.release.id, k.release);
    if (release && release !== "none" && !map.has(release)) map.set(release, { id: release, number: 0, version: null, title: "", state: "published", deletedAt: null });
    return map;
  }, [tickets, release]);

  /* After Unarchive the row disappears: the focus moves to the next row's button (else the previous one, else the table). */
  const table = useRef<HTMLTableElement>(null);
  const after = useRef<{ gone: string; next: string | null } | null>(null);
  const rememberFocus = (row: HTMLElement) => {
    const near = (row.nextElementSibling ?? row.previousElementSibling) as HTMLElement | null;
    after.current = { gone: row.dataset.key ?? "", next: near?.dataset.key ?? null };
  };
  useEffect(() => {
    const pending = after.current;
    if (!pending || tickets.some((k) => k.key === pending.gone)) return;
    after.current = null;
    const active = document.activeElement;
    if (active && active !== document.body && table.current?.contains(active) === false) return; // the user moved on
    const next = pending.next ? table.current?.querySelector<HTMLElement>(`tr[data-key="${pending.next}"] button`) : null;
    (next ?? table.current)?.focus();
  }, [tickets]);

  const [q, setQ] = useState(filters.q);
  const latest = useRef({ filters, setFilters });
  latest.current = { filters, setFilters };
  useEffect(() => setQ(filters.q), [filters.q]);
  useEffect(() => {
    if (q.trim() === latest.current.filters.q) return;
    const h = setTimeout(() => latest.current.setFilters({ ...latest.current.filters, q }), TEXT_DEBOUNCE_MS);
    return () => clearTimeout(h);
  }, [q]);

  const setRelease = (value: string) =>
    setParams((cur) => {
      const next = new URLSearchParams(cur);
      if (value) next.set("release", value);
      else next.delete("release");
      return next;
    }, { replace: true });
  const toggle = (key: "kind" | "assignee", value: string) =>
    setFilters({ ...filters, [key]: filters[key].includes(value) ? filters[key].filter((v) => v !== value) : [...filters[key], value] });

  const releaseItems: MenuItem[] = [
    { value: "", label: t("archive.filter.releaseAny"), checked: release === "", onSelect: () => setRelease("") },
    { value: "none", label: t("archive.filter.releaseNone"), checked: release === "none", onSelect: () => setRelease("none") },
    ...[...seen.values()].map((r) => ({ value: r.id, label: r.number ? releaseShort(t, r) : r.id, checked: release === r.id, onSelect: () => setRelease(r.id) })),
  ];
  const people = principals.filter((p) => p.kind !== "system");

  return (
    <main data-testid="page-archive">
      <div className="page">
        {missing ? (
          <ProjectNotFound />
        ) : (
          <>
            <ProjectTabs slug={slug} search="" current="archive" />
            <form className="filter-bar" role="search" aria-label={t("archive.filter.search")} onSubmit={(e) => e.preventDefault()}>
              <Field
                className="field-search"
                id="archive-q"
                label={t("archive.filter.search")}
                hideLabel
                size="sm"
                type="search"
                placeholder={t("archive.filter.searchPlaceholder")}
                value={q}
                onChange={(e) => setQ(e.target.value)}
              />
              <div className="filter-group">
                <Menu
                  trigger="filter"
                  multiple
                  name={t("filter.kind")}
                  icon={<MiniIcon name="filter" size="sm" />}
                  count={filters.kind.length}
                  items={KINDS.map((k: Kind) => ({ value: k, label: t(`kind.${k}`), checked: filters.kind.includes(k), onSelect: () => toggle("kind", k) }))}
                />
                <Menu
                  trigger="filter"
                  name={t("archive.filter.release")}
                  icon={<Icon name="tag" size="sm" />}
                  count={release !== "" ? 1 : 0}
                  shown={release === "none" ? t("archive.filter.releaseNone") : undefined}
                  items={releaseItems}
                  initialFocus="checked"
                />
                <Menu
                  trigger="filter"
                  multiple
                  name={t("filter.assignee")}
                  icon={<MiniIcon name="filter" size="sm" />}
                  count={filters.assignee.length}
                  items={[
                    ...people.map((p) => ({ value: p.id, label: p.displayName, icon: <Avatar kind={p.kind} name={p.displayName} size="xs" />, checked: filters.assignee.includes(p.id), onSelect: () => toggle("assignee", p.id) })),
                    { value: "none", label: t("filter.unassigned"), checked: filters.assignee.includes("none"), onSelect: () => toggle("assignee", "none") },
                  ]}
                />
                {active ? (
                  <Button variant="ghost" size="sm" onClick={() => setParams(new URLSearchParams(), { replace: true })}>
                    {t("filter.clear")}
                  </Button>
                ) : null}
              </div>
              <p className="filter-count" aria-live="polite">
                {list.hasNextPage ? t("filter.count.more", { n: tickets.length }) : t(tickets.length === 1 ? "filter.count.one" : "filter.count.other", { n: tickets.length })}
              </p>
            </form>
            <Card className="table-wrap">
              <table className="table archive-table" aria-label={t("archive.table")} ref={table} tabIndex={-1}>
                <thead>
                  <tr>
                    <SortTh col="key" sort={sort} onSort={toggleSort}>{t("archive.col.key")}</SortTh>
                    <SortTh col="title" sort={sort} onSort={toggleSort}>{t("archive.col.title")}</SortTh>
                    <SortTh col="kind" sort={sort} onSort={toggleSort}>{t("archive.col.kind")}</SortTh>
                    <SortTh col="closed" sort={sort} onSort={toggleSort}>{t("archive.col.closed")}</SortTh>
                    <SortTh col="archived" sort={sort} onSort={toggleSort}>{t("archive.col.archived")}</SortTh>
                    <SortTh col="release" sort={sort} onSort={toggleSort}>{t("archive.col.release")}</SortTh>
                    <th><span className="sr-only">{t("archive.col.actions")}</span></th>
                  </tr>
                </thead>
                <tbody>
                  {tickets.map((k) => (
                    <Row key={k.id} k={k} slug={slug} onUnarchive={rememberFocus} />
                  ))}
                </tbody>
              </table>
              <LoadError query={list} what={t("archive.loadError")} />
              {list.isSuccess && tickets.length === 0 ? <Card.State>{active ? t("archive.emptyFiltered") : t("archive.empty")}</Card.State> : null}
            </Card>
            {list.hasNextPage ? (
              <div className="list-more">
                <Button size="sm" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
                  {t("archive.more")}
                </Button>
              </div>
            ) : null}
          </>
        )}
      </div>
    </main>
  );
}
