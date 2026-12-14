/* /p/:slug/releases (CL-21): the project's releases, the draft first, then the published ones (newest first). "Make
   release…" opens the same form as the Done column. Where the project's `releases` feature is off the tab is hidden and
   this page says so. */
import { useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import type { ReleaseSummary } from "../api/types";
import { FeatureOff } from "../components/board/FeatureOff";
import { ProjectTabs } from "../components/board/ProjectHeader";
import { useProjectsAuthed } from "../components/board/queries";
import { MakeRelease } from "../components/releases/MakeRelease";
import { allReleases, releaseName, releasePagePath, shortSha } from "../components/releases/format";
import { useReleases, useReleasesFeature } from "../api/releases";
import { ReleaseStateChip } from "../components/releases/StateChip";
import { Button, Card, Chip } from "../components/primitives";
import { SortTh } from "../components/table/SortTh";
import { useTableSort } from "../components/table/sort";
import { RELEASE_SORTS } from "../components/releases/releaseSorts";
import { ProjectNotFound } from "../components/ProjectNotFound";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import ReleasesPhone from "../mobile/pages/Releases";
import "../components/board/board.css";
import "../components/releases/releases.css";
import { Time } from "../components/Time";

function Row({ r, slug }: { r: ReleaseSummary; slug: string }) {
  const { t } = useT();
  return (
    <tr data-release={r.id}>
      <td className="release-num tnum">
        <Link to={releasePagePath(slug, r.id)}>{releaseName(t, r)}</Link>
      </td>
      <td className="list-title">{r.title}</td>
      <td>
        <ReleaseStateChip release={r} />
      </td>
      <td className="release-num release-secondary tnum">{r.ticketCount}</td>
      <td className="release-nowrap release-secondary">{r.publishedAt ? <Time iso={r.publishedAt} /> : t("releases.none")}</td>
      <td className="release-secondary">
        {r.githubTagUrl ? (
          <Chip.Link type="github" href={r.githubTagUrl} target="_blank" rel="noopener noreferrer nofollow" linkKey={t("releases.tag.link", { sha: shortSha(r.tagSha) })} />
        ) : (
          <span className="muted">{t("releases.none")}</span>
        )}
      </td>
      <td className="release-nowrap release-secondary">{t(`releases.appNote.${r.appNote.state}`)}</td>
    </tr>
  );
}


/* CL-474: under 40rem the phone view (src/mobile) shows the releases as rows; the desktop table below is unchanged. */
export default function ReleasesPage() {
  return usePageLayout() ? <ReleasesPhone /> : <DesktopReleases />;
}

function DesktopReleases() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const projects = useProjectsAuthed();
  const feature = useReleasesFeature(slug);
  const { sort, toggle } = useTableSort(RELEASE_SORTS);
  /* Unsorted, the draft leads page one: `draft` (the make-release form) always reads it there. A sorted table is its own query. */
  const unsorted = useReleases(slug, feature.enabled);
  const sorted = useReleases(slug, feature.enabled && sort !== null, sort);
  const list = sort ? sorted : unsorted;
  /* The Done column menu sends people here with `?make=1`: the form opens full width. */
  const [params, setParams] = useSearchParams();
  const [making, setMaking] = useState(params.get("make") === "1");
  const missing = projects.isSuccess && !projects.data.projects.some((p) => p.slug === slug);
  const releases = allReleases(list.data);
  const draftOf = allReleases(unsorted.data);
  const trigger = useRef<HTMLButtonElement>(null);
  const draft = draftOf.find((r) => r.state === "draft");
  return (
    <main data-testid="page-releases">
      <div className="page">
        {missing ? (
          <ProjectNotFound />
        ) : (
          <>
            <ProjectTabs slug={slug} search="" current="releases" />
            {feature.failed && !feature.enabled ? (
              <Card.State role="alert" data-testid="releases-feature-error">
                {t("releases.featureError")}
              </Card.State>
            ) : feature.ready && !feature.enabled ? (
              <FeatureOff slug={slug} title={t("releases.off.title")} text={t("releases.off.text")} testId="releases-off" />
            ) : (
              <>
                <div className="releases-toolbar">
                  {draft ? (
                    <Button variant="primary" to={releasePagePath(slug, draft.id)}>
                      {t("releases.openDraft")}
                    </Button>
                  ) : (
                    <Button variant="primary" ref={trigger} expanded={making} onClick={() => setMaking((o) => !o)}>
                      {t("releases.make")}
                    </Button>
                  )}
                </div>
                {making && !draft ? <MakeRelease
                    slug={slug}
                    onClose={() => {
                      setMaking(false);
                      if (params.has("make")) setParams({}, { replace: true });
                      requestAnimationFrame(() => trigger.current?.focus());
                    }}
                  /> : null}
                <Card className="table-wrap">
                  <table className="table releases-table" aria-label={t("releases.table")}>
                    <thead>
                      <tr>
                        <SortTh col="release" sort={sort} onSort={toggle}>{t("releases.col.release")}</SortTh>
                        <SortTh col="title" sort={sort} onSort={toggle}>{t("releases.col.title")}</SortTh>
                        <th>{t("releases.col.state")}</th>
                        <SortTh col="tickets" sort={sort} onSort={toggle} className="release-secondary">{t("releases.col.tickets")}</SortTh>
                        <SortTh col="published" sort={sort} onSort={toggle} className="release-secondary">{t("releases.col.published")}</SortTh>
                        <SortTh col="tag" sort={sort} onSort={toggle} className="release-secondary">{t("releases.col.tag")}</SortTh>
                        <th className="release-secondary">{t("releases.col.appNote")}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {releases.map((r) => (
                        <Row key={r.id} r={r} slug={slug} />
                      ))}
                    </tbody>
                  </table>
                  {list.isError ? (
                    <Card.State role="alert">
                      {t("releases.loadError")}
                    </Card.State>
                  ) : null}
                  {list.isSuccess && releases.length === 0 ? <Card.State>{t("releases.empty")}</Card.State> : null}
                </Card>
                {list.hasNextPage ? (
                  <div className="list-more">
                    <Button size="sm" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
                      {t("releases.more")}
                    </Button>
                  </div>
                ) : null}
              </>
            )}
          </>
        )}
      </div>
    </main>
  );
}
