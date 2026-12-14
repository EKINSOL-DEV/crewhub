/* The project's archive on a phone (CL-474 slice 9): a search field on top, the archived tickets as the board's two-line rows (each with Unarchive), kind, release and
   assignee filters and the sort in one sheet behind the app bar's filter button. The same hooks, URL filters and sort as the desktop archive; Unarchive is the same action. */
import { useEffect, useMemo, useRef, useState } from "react";
import { useParams, useSearchParams } from "react-router-dom";
import { KINDS, type ReleaseRef } from "../../api/types";
import { LoadError } from "../../components/LoadError";
import { ARCHIVE_SORTS } from "../../components/board/archiveSorts";
import { EMPTY_FILTERS, filtersQuery, toggleValue, useTicketFilters } from "../../components/board/filters";
import { useArchiveActions, useProjectsAuthed } from "../../components/board/queries";
import { usePrincipals } from "../../api/principals";
import { useArchive } from "../../api/archive";
import { releaseShort } from "../../components/board/release";
import { Button, Field } from "../../components/primitives";
import { parseSort, sortQuery } from "../../components/table/sort";
import { ProjectNotFound } from "../../components/ProjectNotFound";
import { useT } from "../../i18n";
import { CardSheet, ChoiceList, type Choice } from "../CardSheet";
import { useProjectBar } from "../projectBar";
import { TicketRow } from "./TicketRow";
import "../phone.css";
import "./projectphone.css";
import "./projectpages.css";
import { formatAgo } from "../../lib/time";

const TEXT_DEBOUNCE_MS = 250;
const RELEASE_RE = /^(none|rl_[0-9A-Z]{12})$/;

export default function ArchivePhone() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const { filters, setFilters } = useTicketFilters();
  const release = RELEASE_RE.test(params.get("release") ?? "") ? params.get("release")! : "";
  const projects = useProjectsAuthed();
  const people = (usePrincipals().data?.principals ?? []).filter((p) => p.kind !== "system");
  const sort = useMemo(() => parseSort(params, ARCHIVE_SORTS), [params]);
  /* The same request as the desktop archive: text, kind, assignee, release and the sort. */
  const qs = useMemo(() => {
    const q = new URLSearchParams(filtersQuery({ ...EMPTY_FILTERS, q: filters.q, kind: filters.kind, assignee: filters.assignee }));
    if (release) q.set("release", release);
    return [q.toString(), sortQuery(sort)].filter(Boolean).join("&");
  }, [filters.q, filters.kind, filters.assignee, release, sort]);
  const list = useArchive(slug, qs);
  const pages = list.data?.pages;
  const tickets = useMemo(() => pages?.flatMap((p) => p.tickets) ?? [], [pages]);
  const actions = useArchiveActions();
  const missing = projects.isSuccess && !projects.data.projects.some((p) => p.slug === slug);
  const on = (filters.q !== "" ? 1 : 0) + filters.kind.length + filters.assignee.length + (release !== "" ? 1 : 0);

  /* The releases to pick from are the ones seen on archived tickets so far (as on the desktop). */
  const seen = useMemo(() => {
    const map = new Map<string, ReleaseRef>();
    for (const k of tickets) if (k.release) map.set(k.release.id, k.release);
    if (release && release !== "none" && !map.has(release)) map.set(release, { id: release, number: 0, version: null, title: "", state: "published", deletedAt: null });
    return map;
  }, [tickets, release]);

  /* The search text is typed in the page and debounced into the URL like the desktop's; Clear empties it too. */
  const [q, setQ] = useState(filters.q);
  /* The URL's search changed from elsewhere (another archive URL, Back): the box follows it, as the desktop's does. */
  const [urlQ, setUrlQ] = useState(filters.q);
  if (urlQ !== filters.q) {
    setUrlQ(filters.q);
    setQ(filters.q);
  }
  const latest = useRef({ filters, setFilters });
  useEffect(() => {
    latest.current = { filters, setFilters };
  });
  useEffect(() => {
    if (q.trim() === latest.current.filters.q) return;
    const h = setTimeout(() => latest.current.setFilters({ ...latest.current.filters, q }), TEXT_DEBOUNCE_MS);
    return () => clearTimeout(h);
  }, [q]);

  const [opener, setOpener] = useState<HTMLElement | null>(null);
  useProjectBar({ slug, current: "archive", archived: null, search: "", filtersOn: on, onFilters: setOpener });

  const setParam = (name: string, value: string) =>
    setParams((cur) => {
      const next = new URLSearchParams(cur);
      if (value) next.set(name, value);
      else next.delete(name);
      return next;
    }, { replace: true });
  const pickSort = (v: string) =>
    setParams((cur) => {
      const next = new URLSearchParams(cur);
      next.delete("sort");
      next.delete("dir");
      if (v) {
        next.set("sort", v);
        next.set("dir", v === "closed" || v === "archived" ? "desc" : "asc"); // the dates: newest first
      }
      return next;
    }, { replace: true });
  const clear = () => {
    setQ("");
    setParams(new URLSearchParams(), { replace: true });
  };

  if (missing)
    return (
      <main data-testid="page-archive">
        <ProjectNotFound />
      </main>
    );
  const releaseChoices: Choice[] = [
    { value: "", label: t("archive.filter.releaseAny") },
    { value: "none", label: t("archive.filter.releaseNone") },
    ...[...seen.values()].map((r) => ({ value: r.id, label: r.number ? releaseShort(t, r) : r.id })),
  ];
  const sortChoices: Choice[] = [{ value: "", label: t("mobile.sort.default") }, ...ARCHIVE_SORTS.map((c) => ({ value: c, label: t(`archive.col.${c}`) }))];
  return (
    <main data-testid="page-archive">
      <div className="phone-page phone-project">
        <form className="phone-search" role="search" aria-label={t("archive.filter.search")} onSubmit={(e) => e.preventDefault()}>
          <Field id="archive-q" label={t("archive.filter.search")} hideLabel size="sm" type="search" placeholder={t("archive.filter.searchPlaceholder")} value={q} onChange={(e) => setQ(e.target.value)} />
        </form>
        {list.isPending ? <p className="phone-empty" role="status">{t("common.loading")}</p> : null}
        <LoadError query={list} what={t("archive.loadError")} />
        {list.isSuccess && tickets.length === 0 ? <p className="phone-empty">{on > 0 ? t("archive.emptyFiltered") : t("archive.empty")}</p> : null}
        {tickets.length > 0 ? (
          <ul className="phone-list" aria-label={t("archive.table")} data-testid="archive-rows">
            {tickets.map((k) => (
              <TicketRow
                key={k.id}
                ticket={k}
                project={t(`kind.${k.kind}`)}
                extra={[formatAgo(t, k.archivedAt), k.release ? releaseShort(t, k.release) : ""].filter(Boolean).join(" · ")}
                action={
                  <Button
                    variant="ghost"
                    size="sm"
                    disabled={actions.pending}
                    aria-label={t("archive.unarchive.label", { key: k.key })}
                    onClick={() => actions.unarchive({ id: k.id, key: k.key, slug, version: k.version, closedAt: k.closedAt })}
                  >
                    {t("archive.unarchive")}
                  </Button>
                }
              />
            ))}
          </ul>
        ) : null}
        {list.hasNextPage ? (
          <div className="phone-more">
            <Button disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>{t("archive.more")}</Button>
          </div>
        ) : null}
      </div>
      {opener ? (
        <CardSheet
          title={t("mobile.filters")}
          opener={opener}
          onClose={() => setOpener(null)}
          footer={<>
            <Button disabled={on === 0 && !sort} onClick={clear}>{t("filter.clear")}</Button>
            <Button variant="primary" onClick={() => setOpener(null)}>{t("mobile.done")}</Button>
          </>}
        >
          <div className="phone-sheet-body">
            <section aria-labelledby="as-sort">
              <h3 className="phone-filter-head" id="as-sort">{t("mobile.sort")}</h3>
              <ChoiceList title={t("mobile.sort")} choices={sortChoices} value={sort?.col ?? ""} onPick={pickSort} />
            </section>
            <section aria-labelledby="as-kind">
              <h3 className="phone-filter-head" id="as-kind">{t("filter.kind")}</h3>
              <ChoiceList title={t("filter.kind")} choices={KINDS.map((k) => ({ value: k, label: t(`kind.${k}`) }))} value={filters.kind} onPick={(v) => setFilters({ ...filters, kind: toggleValue(filters.kind, v) })} />
            </section>
            <section aria-labelledby="as-release">
              <h3 className="phone-filter-head" id="as-release">{t("archive.filter.release")}</h3>
              <ChoiceList title={t("archive.filter.release")} choices={releaseChoices} value={release} onPick={(v) => setParam("release", v)} />
            </section>
            <section aria-labelledby="as-assignee">
              <h3 className="phone-filter-head" id="as-assignee">{t("filter.assignee")}</h3>
              <ChoiceList title={t("filter.assignee")} choices={[...people.map((p) => ({ value: p.id, label: p.displayName })), { value: "none", label: t("filter.unassigned") }]} value={filters.assignee} onPick={(v) => setFilters({ ...filters, assignee: toggleValue(filters.assignee, v) })} />
            </section>
          </div>
        </CardSheet>
      ) : null}
    </main>
  );
}
