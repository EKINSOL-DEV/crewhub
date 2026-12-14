/* /p/:slug/milestones (CL-37): the project's milestones by position, each with its progress, and a last row that leads to
   the tickets in no milestone. Where the project's `milestones` feature is off the tab is hidden and this page is NotFound. */
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import type { MilestoneSummary } from "../api/types";
import { FeatureOff } from "../components/board/FeatureOff";
import { ProjectTabs } from "../components/board/ProjectHeader";
import { useProjectsAuthed } from "../components/board/queries";
import { MilestoneIcon } from "../components/board/icons";
import { EMPTY_COUNTS, noMilestonePath } from "../components/milestones/format";
import { MilestoneRow } from "../components/milestones/MilestoneRow";
import { NewMilestone } from "../components/milestones/NewMilestone";
import { useMilestones, useMilestonesFeature, useMilestonesProgress } from "../api/milestones";
import { useMilestoneActions } from "../components/milestones/useMilestoneActions";
import { Button, Card } from "../components/primitives";
import { ProjectNotFound } from "../components/ProjectNotFound";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import MilestonesPhone from "../mobile/pages/Milestones";
import "../components/board/board.css";
import "../components/milestones/milestones.css";

/* CL-474: under 40rem the phone view (src/mobile) shows the milestones as rows; the desktop page below is unchanged. */
export default function MilestonesPage() {
  return usePageLayout() ? <MilestonesPhone /> : <DesktopMilestones />;
}

/** The feature is off for this project: the project's tabs stay and the page says so (it used to be the app's "Page not found"). */
function MilestonesOff({ slug }: { slug: string }) {
  const { t } = useT();
  return (
    <main data-testid="page-milestones">
      <div className="page">
        <ProjectTabs slug={slug} search="" current="milestones" />
        <FeatureOff slug={slug} title={t("milestones.off.title")} text={t("milestones.off.text")} testId="milestones-off" />
      </div>
    </main>
  );
}

function DesktopMilestones() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const projects = useProjectsAuthed();
  const feature = useMilestonesFeature(slug);
  const [archived, setArchived] = useState(false);
  const list = useMilestones(slug, archived, feature.enabled);
  const progress = useMilestonesProgress(slug, feature.enabled);
  const missing = projects.isSuccess && !projects.data.projects.some((p) => p.slug === slug);
  const rows: MilestoneSummary[] = list.data?.pages.flatMap((p) => p.milestones) ?? [];
  const ids = rows.map((r) => r.id);
  const counts = progress.data?.progress ?? {};
  const menuFor = useMilestoneActions(slug, ids);

  if (feature.ready && !feature.enabled) return <MilestonesOff slug={slug} />;
  return (
    <main data-testid="page-milestones">
      <div className="page">
        {missing ? (
          <ProjectNotFound />
        ) : (
          <>
            <ProjectTabs slug={slug} search="" current="milestones" />
            {feature.failed && !feature.enabled ? (
              <Card.State role="alert" data-testid="milestones-feature-error">
                {t("milestones.featureError")}
              </Card.State>
            ) : !feature.ready ? (
              <Card.State>{t("milestones.loading")}</Card.State>

            ) : (
              <div className="milestones-grid">
                <Card aria-labelledby="milestones-title">
                  <Card.Header
                    title={t("milestones.title")}
                    titleId="milestones-title"
                    action={
                      <Button variant="ghost" size="sm" pressed={archived} onClick={() => setArchived((a) => !a)}>
                        {t("milestones.showArchived")}
                      </Button>
                    }
                  />
                  <ul className="list" aria-labelledby="milestones-title" data-testid="milestone-list">
                    {rows.map((m, i) => (
                      <MilestoneRow key={m.id} m={m} slug={slug} counts={counts[m.id] ?? EMPTY_COUNTS} items={menuFor(m, i)} />
                    ))}
                    <li>
                      <Link className="row row-none" to={noMilestonePath(slug)} data-testid="no-milestone">
                        <MilestoneIcon state="none" />
                        <span className="row-title">{t("milestones.none")}</span>
                        <span className="row-meta">{t("milestones.none.see")}</span>
                      </Link>
                    </li>
                  </ul>
                  {list.isError ? (
                    <Card.State role="alert">
                      {t("milestones.loadError")}
                    </Card.State>
                  ) : null}
                  {list.isSuccess && rows.length === 0 ? <Card.State>{archived ? t("milestones.emptyArchived") : t("milestones.empty")}</Card.State> : null}
                </Card>
                {list.hasNextPage ? (
                  <div className="list-more">
                    <Button size="sm" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
                      {t("milestones.more")}
                    </Button>
                  </div>
                ) : null}
                <NewMilestone slug={slug} />
              </div>
            )}
          </>
        )}
      </div>
    </main>
  );
}
