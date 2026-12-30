/* An archived project on its Board and List (CL-26 T47b). It is in no project list, so the pages resolve their slug here: the
   list first, and only when the list does not have the slug GET /api/projects/{slug} (an ordinary board asks nothing extra).
   The pages are writable only for `active`, a project positively found active; while that is not known (`loading`) and for an
   archived one they are read-only. Only a 404 is `missing`; a failed lookup (network, 5xx) is `error`, and `retry` asks again.
   The banner says that the project is archived; an admin can restore it there. */
import { ApiError } from "../../api/client";
import { useProject } from "../../api/projects";
import type { ProjectOut } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Button, Card } from "../primitives";
import { RestoreProject } from "../settings/projects/DangerZone";
import { useProjectsAuthed } from "./queries";
import { formatDay } from "../../lib/time";

export interface ProjectState {
  state: "active" | "archived" | "missing" | "loading" | "error";
  /** The project, when it is archived. */
  archived: ProjectOut | null;
  retry: () => void;
}

const is404 = (e: unknown) => e instanceof ApiError && e.status === 404;

export function useProjectState(slug: string): ProjectState {
  const projects = useProjectsAuthed();
  const listed = projects.data?.projects.some((p) => p.slug === slug) ?? false;
  const one = useProject(slug, projects.isSuccess && !listed);
  const retry = () => void (projects.isError ? projects.refetch() : one.refetch());
  const as = (state: ProjectState["state"], archived: ProjectOut | null = null): ProjectState => ({ state, archived, retry });
  if (listed) return as("active");
  /* The list itself failed and has nothing to show: the project cannot be resolved (a refetch that fails keeps the old list). */
  if (!projects.data) return as(projects.isError ? "error" : "loading");
  if (one.data?.project.archivedAt) return as("archived", one.data.project);
  /* Found and not archived: it was restored a moment ago, the list is on its way. */
  if (one.data) return as("active");
  if (one.isError) return as(is404(one.error) ? "missing" : "error");
  return as("loading");
}

export function ArchivedBanner({ project }: { project: ProjectOut }) {
  const { t } = useT();
  const { isAdmin } = useSession();
  const when = project.archivedAt ? formatDay(project.archivedAt) : "";
  return (
    <Card variant="notice" role="status" data-testid="archived-banner">
      <Card.Body>
        <p className="notice-text">
          <span className="notice-title">{t("project.banner.title")}</span>
          <span className="notice-hint">
            {project.archivedBy ? t("project.banner.by", { date: when, name: project.archivedBy.displayName }) : t("project.banner.on", { date: when })}{" "}
            {t(isAdmin ? "project.banner.admin" : "project.banner.member")}
            {project.leadOff ? <> {t("project.lead.off", { name: project.lead.displayName })}</> : null}
          </span>
        </p>
        {isAdmin ? (
          <>
            <Button variant="link" size="sm" to={`/settings/projects/${encodeURIComponent(project.slug)}`}>{t("project.banner.settings")}</Button>
            <RestoreProject project={project} />
          </>
        ) : null}
      </Card.Body>
    </Card>
  );
}

/** The project could not be looked up (not a 404): say so, and offer to ask again. */
export function ProjectLookupError({ onRetry }: { onRetry: () => void }) {
  const { t } = useT();
  return (
    <div className="empty board-state" role="alert" data-testid="project-lookup-error">
      <span className="empty-text">{t("project.loadError")}</span>
      <Button size="sm" onClick={onRetry}>{t("board.retry")}</Button>
    </div>
  );
}
