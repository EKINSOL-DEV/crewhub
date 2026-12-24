/* /settings/projects/:slug (admin): one project, a side menu of nine pages (CL-197): General (the project's own path), Lead and session,
   Repos, Roles, Features, Rules, Labels, History, Danger zone. An archived project is shown read-only. The layout loads the project through
   GET /api/projects/{slug}, which resolves archived ones, and hands it to the item pages. */
import { useMemo } from "react";
import { useOutletContext, useParams, useSearchParams } from "react-router-dom";
import { fromSetupQuery, projectSetupLink } from "../components/onboarding/projectLinks";
import { ApiError } from "../api/client";
import type { ProjectOut } from "../api/types";
import { Crumbs } from "../components/Crumbs";
import { Button, Card } from "../components/primitives";
import AdminOnly from "../components/settings/AdminOnly";
import { projectCrumbs } from "../components/settings/settingsCrumbs";
import { DangerZone } from "../components/settings/projects/DangerZone";
import { Features } from "../components/settings/projects/Features";
import { Roles } from "../components/settings/projects/Roles";
import { Rules } from "../components/settings/projects/Rules";
import { History } from "../components/settings/projects/History";
import { General } from "../components/settings/projects/General";
import { LabelsCard } from "../components/settings/projects/LabelsCard";
import { LeadSession } from "../components/settings/projects/LeadSession";
import { ReposCard } from "../components/settings/projects/ReposCard";
import { useProject } from "../api/projects";
import SettingsSide from "../components/settings/SettingsSide";
import { projectSide } from "../components/settings/sideMenus";
import { ProjectNotFound } from "../components/ProjectNotFound";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import { ProjectFrame } from "../mobile/pages/Project";
import "../components/settings/projects/projects.css";

interface ProjectCtx {
  project: ProjectOut;
  readOnly: boolean;
}
const useProjectCtx = () => useOutletContext<ProjectCtx>();

export default function SettingsProjectPage() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const phone = usePageLayout(); // CL-474: the phone frames the same pages with a segmented row (src/mobile/pages/Project.tsx)
  const q = useProject(slug);
  const project = q.data?.project;
  const missing = q.error instanceof ApiError && q.error.status === 404;
  const [params] = useSearchParams();
  const fromSetup = params.get("from") === "setup";
  const defs = useMemo(() => {
    const groups = projectSide(slug);
    if (!fromSetup) return groups;
    return groups.map((group) => ({
      ...group,
      items: group.items.map((item) => ({ ...item, to: item.to + fromSetupQuery(slug) })),
    }));
  }, [slug, fromSetup]);
  const ctx = useMemo(() => (project ? { project, readOnly: project.archivedAt !== null } : undefined), [project]);
  return (
    <AdminOnly>
      <section className="projects-page" data-testid="settings-project" aria-label={t("project.page")}>
        {phone ? null : (
          <div>
            <Crumbs items={projectCrumbs(t, slug, project?.name)} />
            <h2 className="page-title" data-testid="project-title">{project?.name ?? slug}</h2>
          </div>
        )}
        {q.isPending ? <Card.State role="status">{t("common.loading")}</Card.State> : null}
        {missing ? (
          <ProjectNotFound text={t("project.notFound.text")} back={{ label: t("project.notFound.back"), to: "/settings/projects" }} />
        ) : q.isError ? (
          <Card.State role="alert">{t("project.loadError")}</Card.State>
        ) : null}
        {fromSetup ? <div><Button to={projectSetupLink(slug)}>{t("onboarding.project.back")}</Button></div> : null}
        {project && phone ? <ProjectFrame slug={slug} project={project} ctx={ctx} defs={defs} /> : null}
        {project && !phone ? (
          <>
            {project.archivedAt ? (
              <Card variant="notice" data-testid="project-archived" role="status">
                <Card.Body>
                  <p>{t("project.archivedNotice")} {t("project.archivedNotice.restore")}</p>
                </Card.Body>
              </Card>
            ) : null}
            <SettingsSide defs={defs} label="settings.side.projectPages" testId="settings-side-project" context={ctx} />
          </>
        ) : null}
      </section>
    </AdminOnly>
  );
}

export function ProjectGeneralPage() {
  const { project, readOnly } = useProjectCtx();
  return <General project={project} readOnly={readOnly} />;
}
export function ProjectLeadPage() {
  const { project, readOnly } = useProjectCtx();
  return <LeadSession project={project} readOnly={readOnly} />;
}
export function ProjectReposPage() {
  const { project, readOnly } = useProjectCtx();
  return <ReposCard project={project} readOnly={readOnly} />;
}
export function ProjectRolesPage() {
  const { project, readOnly } = useProjectCtx();
  return <Roles key={project.slug} slug={project.slug} readOnly={readOnly} />;
}
export function ProjectFeaturesPage() {
  const { project, readOnly } = useProjectCtx();
  return <Features slug={project.slug} readOnly={readOnly} />;
}
export function ProjectRulesPage() {
  const { project, readOnly } = useProjectCtx();
  return <Rules slug={project.slug} readOnly={readOnly} />;
}
export function ProjectLabelsPage() {
  const { project, readOnly } = useProjectCtx();
  return <LabelsCard slug={project.slug} readOnly={readOnly} />;
}
export function ProjectHistoryPage() {
  const { project } = useProjectCtx();
  return <History slug={project.slug} />;
}
export function ProjectDangerPage() {
  const { project } = useProjectCtx();
  return <DangerZone project={project} />;
}
