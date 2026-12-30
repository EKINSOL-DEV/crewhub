/* /settings/projects (admin): the projects in the admin order, Move up and Move down (each saves the whole order, compare-and-swap on
   its revision), Edit, "Show archived", and the "New project" button to the wizard (`/settings/projects/new`, CL-79a). */
import { useState } from "react";
import { Link } from "react-router-dom";
import type { ProjectOut } from "../api/types";
import { Avatar } from "../components/Avatar";
import { Icon } from "../components/Icon";
import { Button, Card, Chip, Field } from "../components/primitives";
import AdminOnly from "../components/settings/AdminOnly";
import { isConflict } from "../api/errors";
import { useAdminProjects, useReorderProjects } from "../api/projects";
import { routeCell } from "../components/settings/projects/route";
import { useToast } from "../components/Toast";
import { LoadError } from "../components/LoadError";
import { useT } from "../i18n";
import "../components/settings/projects/projects.css";
import "../components/settings/table.css";
import { ProjectMark } from "../components/ProjectMark";
import { usePageLayout } from "../mobile/layout";
import ProjectsPhone from "../mobile/pages/Projects";
import { nameOrOff } from "../components/leadName";

function ProjectRow({ project, first, last, busy, onMove }: { project: ProjectOut; first: boolean; last: boolean; busy: boolean; onMove: (slug: string, by: -1 | 1) => void }) {
  const { t } = useT();
  const archived = project.archivedAt !== null;
  return (
    <tr data-slug={project.slug}>
      <td>
        <span className="project-cell">
          <ProjectMark project={project} />
          <Link to={`/settings/projects/${project.slug}`}>{project.name}</Link>
        </span>
      </td>
      <td className="cell-mono">{project.key}</td>
      <td><span className="actor"><Avatar kind="agent" name={project.lead.displayName} size="xs" /><span className="actor-name">{nameOrOff(t, project.lead.displayName, project.leadOff)}</span></span></td>
      <td className="col-hide-narrow">{routeCell(t, project.effectiveRoute)}</td>
      <td className="col-hide-narrow">{project.repoCount}</td>
      <td className="col-hide-narrow">{project.ticketTotal}</td>
      <td>{archived ? <Chip>{t("projects.archived")}</Chip> : <Chip>{t("projects.active")}</Chip>}</td>
      <td>
        <div className="cell-actions">
          {archived ? null : (
            <>
              <Button size="sm" iconOnly icon={<Icon name="arrow-up" size="sm" />} aria-label={t("projects.moveUp", { name: project.name })} disabled={first || busy} onClick={() => onMove(project.slug, -1)} />
              <Button size="sm" iconOnly icon={<Icon name="arrow-down" size="sm" />} aria-label={t("projects.moveDown", { name: project.name })} disabled={last || busy} onClick={() => onMove(project.slug, 1)} />
            </>
          )}
          <Button size="sm" to={`/settings/projects/${project.slug}`} aria-label={t("projects.editLabel", { name: project.name })}>{t("projects.edit")}</Button>
        </div>
      </td>
    </tr>
  );
}

/* CL-474: the phone view is src/mobile/pages/Projects.tsx (rows, not a table); the desktop page below is unchanged. */
export default function SettingsProjectsPage() {
  return usePageLayout() ? <ProjectsPhone /> : <DesktopProjectsPage />;
}

function DesktopProjectsPage() {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const [archived, setArchived] = useState(false);
  const list = useAdminProjects(archived);
  const reorder = useReorderProjects();
  const rows = list.data?.projects ?? [];
  const active = rows.filter((p) => p.archivedAt === null);

  function move(slug: string, by: -1 | 1) {
    const slugs = active.map((p) => p.slug);
    const at = slugs.indexOf(slug);
    const to = at + by;
    if (at < 0 || to < 0 || to >= slugs.length) return;
    [slugs[at], slugs[to]] = [slugs[to], slugs[at]];
    reorder.mutate({ orderRevision: list.data?.orderRevision ?? 1, slugs }, {
      onSuccess: () => toast(t("projects.moved")),
      onError: (e) => (isConflict(e) ? toast(t("project.conflictTitle"), t("project.conflictText")) : toastError(e)),
    });
  }
  return (
    <AdminOnly>
      <section className="projects-page" data-testid="settings-projects" aria-label={t("projects.page")}>
        <Card as="section" aria-labelledby="projects-title">
          <Card.Header title={t("projects.title")} titleId="projects-title" action={<Button size="sm" variant="primary" to="/settings/projects/new" icon={<Icon name="plus" size="sm" />}>{t("projects.new")}</Button>} />
          <div className="projects-toolbar">
            <Field control="checkbox" label={t("projects.showArchived")} checked={archived} onChange={(e) => setArchived(e.target.checked)} />
          </div>
          <LoadError query={list} what={t("projects.loadError")} />
          <div className="table-wrap">
            <table className="table projects-table" aria-label={t("projects.list")}>
              <thead>
                <tr>
                  <th>{t("projects.col.name")}</th>
                  <th>{t("projects.col.key")}</th>
                  <th>{t("projects.col.lead")}</th>
                  <th className="col-hide-narrow">{t("projects.col.route")}</th>
                  <th className="col-hide-narrow">{t("projects.col.repos")}</th>
                  <th className="col-hide-narrow">{t("projects.col.tickets")}</th>
                  <th>{t("projects.col.state")}</th>
                  <th><span className="sr-only">{t("projects.col.actions")}</span></th>
                </tr>
              </thead>
              <tbody>
                {rows.map((p) => {
                  const at = active.findIndex((a) => a.slug === p.slug);
                  return <ProjectRow key={p.id} project={p} first={at === 0} last={at === active.length - 1} busy={reorder.isPending || list.isFetching} onMove={move} />;
                })}
              </tbody>
            </table>
          </div>
          {list.isSuccess && rows.length === 0 ? <Card.State>{t("projects.empty")}</Card.State> : null}
        </Card>
      </section>
    </AdminOnly>
  );
}
