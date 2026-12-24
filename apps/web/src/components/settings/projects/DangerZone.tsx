/* Project page, Danger zone (CL-26 T47b): archive an active project, restore an archived one, each behind a ConfirmRow and a
   compare-and-swap on the project's revision. An archive the server refuses because work is in flight (409 `project_busy`)
   shows what is in the way: the open deliveries and the release draft. The Inbox cannot be archived. Restoring replays nothing.
   `RestoreProject` is also the action of the archived banner on the Board and the List. */
import { useArchiveProject } from "../../../api/projects";
import { useState } from "react";
import { ApiError } from "../../../api/client";
import type { ProjectOut } from "../../../api/types";
import { useT } from "../../../i18n";
import { INBOX_SLUG } from "../../../state/sidebarOrder";
import { Button, Card } from "../../primitives";
import { releasePagePath } from "../../releases/format";
import { useToast } from "../../Toast";
import { useProjectsAuthed } from "../../board/queries";
import { useTeam } from "../../../api/team";
import { ConfirmRow, useConfirm } from "../confirm";
import { archiveLeadNote } from "./archiveNote";
import { isConflict } from "../../../api/errors";
import "./danger.css";


/** What the server found in the way of an archive (`project_busy`'s detail). */
export interface ProjectBusy {
  deliveries: number;
  draftRelease: string | null;
}

export function busyOf(e: unknown): ProjectBusy | null {
  if (!(e instanceof ApiError) || e.code !== "project_busy") return null;
  const d = (e.detail ?? {}) as { deliveries?: unknown; draftRelease?: unknown };
  return { deliveries: typeof d.deliveries === "number" ? d.deliveries : 0, draftRelease: typeof d.draftRelease === "string" ? d.draftRelease : null };
}

function useOutcome(name: string) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  return {
    done: (key: string) => toast(t(key, { name })),
    failed: (e: unknown) => {
      /* CL-542: the two refusals of the domain, in the owner's words (the count of open tickets in the sentence) */
      if (e instanceof ApiError && e.code === "project_open_tickets") {
        const n = Number((e.detail as { openTickets?: unknown } | null)?.openTickets);
        return toast(t(n === 1 ? "error.project_open_tickets.one" : "error.project_open_tickets", { n: Number.isFinite(n) ? n : 0 }));
      }
      return isConflict(e) ? toast(t("project.conflictTitle"), t("project.conflictText")) : toastError(e);
    },
  };
}

export function RestoreProject({ project }: { project: ProjectOut }) {
  const { t } = useT();
  const confirm = useConfirm();
  const restore = useArchiveProject(project.slug, "restore");
  const outcome = useOutcome(project.name);
  return confirm.open ? (
    <ConfirmRow
      confirm={confirm}
      question={[t("project.danger.restoreConfirm", { name: project.name }), project.leadOff ? t("project.lead.off", { name: project.lead.displayName }) : ""].filter(Boolean).join(" ")}
      disabled={restore.isPending}
      onConfirm={() => restore.mutate({ revision: project.revision }, { onSuccess: () => outcome.done("project.danger.restored"), onError: outcome.failed })}
    />
  ) : (
    <Button size="sm" ref={confirm.trigger} disabled={restore.isPending} data-testid="project-restore" onClick={confirm.ask}>
      {t("project.danger.restore")}
    </Button>
  );
}

function ArchiveProject({ project }: { project: ProjectOut }) {
  const { t } = useT();
  const confirm = useConfirm();
  const archive = useArchiveProject(project.slug, "archive");
  const outcome = useOutcome(project.name);
  const [busy, setBusy] = useState<ProjectBusy | null>(null);
  const isInbox = project.slug === INBOX_SLUG;
  const note = archiveLeadNote(project, useProjectsAuthed().data?.projects ?? [], useTeam().data); /* CL-542: a running lead of other projects is named before the click */
  const run = () =>
    archive.mutate(
      { revision: project.revision },
      {
        onSuccess: () => {
          setBusy(null);
          outcome.done("project.danger.archived");
        },
        onError: (e) => {
          const found = busyOf(e);
          setBusy(found);
          if (!found) outcome.failed(e);
        },
      },
    );
  return (
    <>
      <div className="danger-row">
        <p className="danger-text">
          <strong>{t("project.danger.archiveTitle")}</strong>
          <span className="subtle">{t(isInbox ? "error.project_protected" : "project.danger.archiveText")}</span>
        </p>
        {confirm.open ? (
          <ConfirmRow confirm={confirm} question={t("project.danger.archiveConfirm", { name: project.name })} disabled={archive.isPending} onConfirm={run} />
        ) : (
          <Button variant="danger" size="sm" ref={confirm.trigger} disabled={isInbox || archive.isPending} data-testid="project-archive" onClick={confirm.ask}>
            {t("project.danger.archive")}
          </Button>
        )}
      </div>
      {confirm.open && note ? (
        <p className="subtle" role="note" data-testid="archive-lead-note">{t(note.count === 1 ? "project.danger.archiveLeadRuns.one" : "project.danger.archiveLeadRuns", note)}</p>
      ) : null}
      {busy ? (
        <div className="danger-busy" role="alert" data-testid="project-busy">
          <p className="danger-busy-title">{t("project.danger.busy")}</p>
          <dl className="notice-facts">
            <div>
              <dt>{t("project.danger.busyDeliveries")}</dt>
              <dd data-testid="busy-deliveries">{busy.deliveries}</dd>
            </div>
            <div>
              <dt>{t("project.danger.busyDraft")}</dt>
              <dd data-testid="busy-draft">
                {busy.draftRelease ? (
                  <Button variant="link" size="sm" to={releasePagePath(project.slug, busy.draftRelease)}>{t("project.danger.busyDraftOpen")}</Button>
                ) : (
                  t("project.danger.busyDraftNone")
                )}
              </dd>
            </div>
          </dl>
          <p className="subtle">{t("project.danger.busyHint")}</p>
        </div>
      ) : null}
    </>
  );
}

export function DangerZone({ project }: { project: ProjectOut }) {
  const { t } = useT();
  return (
    <Card as="section" aria-labelledby="danger-title" data-testid="project-danger-zone">
      <Card.Header title={t("project.danger")} titleId="danger-title" />
      <Card.Body className="stack danger-body">
        {project.archivedAt === null ? (
          <ArchiveProject project={project} />
        ) : (
          <div className="danger-row">
            <p className="danger-text">
              <strong>{t("project.danger.restoreTitle")}</strong>
              <span className="subtle">{t("project.danger.restoreText")}</span>
            </p>
            <RestoreProject project={project} />
          </div>
        )}
      </Card.Body>
    </Card>
  );
}
