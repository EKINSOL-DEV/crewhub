/* The project's releases on a phone (CL-474 slice 9b): the draft first, then the published ones, as the board's two-line rows (state, `Release · title`, then
   `tickets · published · app note`); the sort is a sheet behind the app bar's button; the app bar's + is Make release, which opens as its own step page (the same
   `?make=1` the Done column menu already uses) or, while a draft exists, opens that draft. The same hooks, feature switch and permissions as the desktop page. */
import { useCallback, useMemo, useState, type MouseEvent } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import type { ReleaseSummary } from "../../api/types";
import { LoadError } from "../../components/LoadError";
import { Notice } from "../../components/Notice";
import { useProjectsAuthed } from "../../components/board/queries";
import { Icon } from "../../components/Icon";
import { Button, Chip } from "../../components/primitives";
import { MakeRelease } from "../../components/releases/MakeRelease";
import { allReleases, releaseName, releasePagePath, releaseStateKey } from "../../components/releases/format";
import { RELEASE_SORTS } from "../../components/releases/releaseSorts";
import { useRetryProjectFeatures } from "../../api/projects";
import { useReleases, useReleasesFeature } from "../../api/releases";
import { parseSort } from "../../components/table/sort";
import { ProjectNotFound } from "../../components/ProjectNotFound";
import { useT } from "../../i18n";
import { CardSheet, ChoiceList, type Choice } from "../CardSheet";
import { useProjectBar } from "../projectBar";
import "../phone.css";
import "./projectphone.css";
import "./projectpages.css";
import { NO_ACTION } from "../appbar";
import { formatAgo } from "../../lib/time";

function StateIcon({ r }: { r: ReleaseSummary }) {
  const key = releaseStateKey(r);
  if (key === "deleted") return <Chip.Status value="done" resolution="rejected" iconOnly />;
  return <Chip.Status value={key === "published" ? "done" : key === "requested" ? "review" : "backlog"} iconOnly />;
}

export default function ReleasesPhone() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const projects = useProjectsAuthed();
  const feature = useReleasesFeature(slug);
  const retryFeatures = useRetryProjectFeatures(slug);
  const [params, setParams] = useSearchParams();
  const sort = useMemo(() => parseSort(params, RELEASE_SORTS), [params]);
  /* Unsorted, the draft leads page one; a sorted list is its own query (as on the desktop). */
  const unsorted = useReleases(slug, feature.enabled);
  const sorted = useReleases(slug, feature.enabled && sort !== null, sort);
  const list = sort ? sorted : unsorted;
  const releases = allReleases(list.data);
  const draft = allReleases(unsorted.data).find((r) => r.state === "draft");
  const missing = projects.isSuccess && !projects.data.projects.some((p) => p.slug === slug);
  const making = params.get("make") === "1" && !draft;
  const [opener, setOpener] = useState<HTMLElement | null>(null);

  /* The desktop's condition: the feature is on (also by the fallback after a failed request). The + is there then: Make release, or the draft that already exists. */
  const usable = feature.enabled && !missing;
  const draftId = draft?.id ?? null;
  const make = useCallback((e: MouseEvent<HTMLElement>) => {
    e.currentTarget.blur();
    setParams({ make: "1" });
  }, [setParams]);
  const plus = useMemo(
    () => draftId ? (
      <Button variant="primary" size="sm" iconOnly to={releasePagePath(slug, draftId)} icon={<Icon name="plus" />} aria-label={t("releases.openDraft")} />
    ) : (
      <Button variant="primary" size="sm" iconOnly icon={<Icon name="plus" />} aria-label={t("releases.make")} onClick={make} />
    ),
    [t, slug, draftId, make],
  );
  useProjectBar({ slug, current: "releases", archived: null, search: "", filtersOn: sort ? 1 : 0, onFilters: making ? undefined : setOpener, end: usable ? plus : NO_ACTION });

  /* A column sorts ascending first, the dates and counts descending (newest and biggest first); picking the column that is on reverses it, as a second click on a desktop header does. */
  const pickSort = (v: string) =>
    setParams((cur) => {
      const next = new URLSearchParams(cur);
      next.delete("sort");
      next.delete("dir");
      if (v) {
        next.set("sort", v);
        next.set("dir", sort?.col === v ? (sort.dir === "asc" ? "desc" : "asc") : v === "published" || v === "tickets" ? "desc" : "asc");
      }
      return next;
    }, { replace: true });

  if (missing)
    return (
      <main data-testid="page-releases">
        <ProjectNotFound />
      </main>
    );
  const sortChoices: Choice[] = [{ value: "", label: t("mobile.sort.default") }, ...RELEASE_SORTS.map((c) => ({ value: c, label: sort?.col === c ? `${t(`releases.col.${c}`)} · ${t(sort.dir === "asc" ? "mobile.sort.asc" : "mobile.sort.desc")}` : t(`releases.col.${c}`) }))];
  return (
    <main data-testid="page-releases">
      <div className="phone-page phone-project">
        {/* The feature request is still pending (not on, not answered, not failed): a loading line, never an empty page. */}
        {!feature.ready && !feature.failed && !feature.enabled && !missing ? <p className="phone-empty" role="status">{t("common.loading")}</p> : null}
        {feature.failed && !feature.enabled ? <Notice title={t("releases.featureError.title")} text={t("releases.featureError")} way={{ label: t("board.retry"), onClick: retryFeatures }} testId="releases-feature-error" /> : null}
        {feature.ready && !feature.enabled ? (
          <div className="empty board-state" data-testid="releases-off">
            <span className="empty-title">{t("releases.off.title")}</span>
            <span className="empty-text">{t("releases.off.text")}</span>
          </div>
        ) : null}
        {usable && making ? (
          <div className="phone-step">
            <MakeRelease slug={slug} onClose={() => setParams({}, { replace: true })} />
          </div>
        ) : null}
        {usable && !making ? (
          <>
            {list.isPending ? <p className="phone-empty" role="status">{t("common.loading")}</p> : null}
            <LoadError query={list} what={t("releases.loadError")} />
            {list.isSuccess && releases.length === 0 ? <p className="phone-empty">{t("releases.empty")}</p> : null}
            {releases.length > 0 ? (
              <ul className="phone-list" aria-label={t("releases.table")} data-testid="release-rows">
                {releases.map((r) => (
                  <li key={r.id} data-release={r.id}>
                    <Link className="row-stack" to={releasePagePath(slug, r.id)}>
                      <StateIcon r={r} />
                      <span className="row-stack-title">{releaseName(t, r)} · {r.title}</span>
                      <span className="row-stack-meta">{[t(`releases.state.${releaseStateKey(r)}`), t(r.ticketCount === 1 ? "release.tickets.one" : "release.tickets", { n: r.ticketCount }), r.publishedAt ? formatAgo(t, r.publishedAt) : "", t(`releases.appNote.${r.appNote.state}`)].filter(Boolean).join(" · ")}</span>
                      <span className="trail"><Icon name="chevron-right" /></span>
                    </Link>
                  </li>
                ))}
              </ul>
            ) : null}
            {list.hasNextPage ? (
              <div className="phone-more">
                <Button disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>{t("releases.more")}</Button>
              </div>
            ) : null}
          </>
        ) : null}
      </div>
      {opener && usable && !making ? (
        <CardSheet title={t("mobile.sort")} opener={opener} onClose={() => setOpener(null)}>
          <ChoiceList title={t("mobile.sort")} choices={sortChoices} value={sort?.col ?? ""} onPick={(v) => { pickSort(v); setOpener(null); }} />
        </CardSheet>
      ) : null}
    </main>
  );
}
