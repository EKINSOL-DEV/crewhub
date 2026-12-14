/* /p/:slug/milestones/:ref (CL-37): one milestone. Header, description, counts, tickets and the danger row (archive, delete).
   The burn-up and the hand-off arrive with M4b and M7 in the two slots below. Where the feature is off this is NotFound. */
import { useNavigate, useParams } from "react-router-dom";
import { ApiError } from "../api/client";
import { isConflict } from "../api/errors";
import type { Milestone } from "../api/types";
import { ProjectTabs } from "../components/board/ProjectHeader";
import { CountsCard } from "../components/milestones/CountsCard";
import { EMPTY_COUNTS, isOpen, milestonesPath } from "../components/milestones/format";
import { Insights } from "../components/milestones/Insights";
import { MilestoneHeader } from "../components/milestones/MilestoneHeader";
import {
  useArchiveMilestone, useDeleteMilestone, useMilestone, useMilestoneProgress, useMilestonesFeature, usePatchMilestone,
} from "../api/milestones";
import { Button, Card } from "../components/primitives";
import { TicketsCard } from "../components/milestones/TicketsCard";
import RichTextEditor from "../components/richtext/RichTextEditor";
import { useDescriptionEdit } from "../components/richtext/useDescriptionEdit";
import { ConfirmRow, useConfirm } from "../components/settings/confirm";
import { useToast } from "../components/Toast";
import { RichView } from "../components/ticket/Rich";
import { ProjectPrRepo } from "../components/ticket/TicketKeyLink";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import { ProjectBarOnly } from "../mobile/ProjectBarOnly";
import "../components/board/board.css";
import "../components/milestones/milestones.css";
import NotFoundPage from "./NotFound";


function Description({ milestone: m, slug }: { milestone: Milestone; slug: string }) {
  const { t } = useT();
  const patch = usePatchMilestone(slug);
  const canEdit = isOpen(m.state) && m.archivedAt === null;
  /* "Reload" below takes the current revision (the page refetched on the 409) and keeps the typed text. */
  const { editing, setEditing, draft, setDraft, problem, conflict, setConflict, setStartRevision, empty, changed, start, save } = useDescriptionEdit({
    saved: m.description,
    revision: m.revision,
    words: { saved: t("milestones.description.saved"), tooLong: t("milestones.description.tooLong"), noAttachments: t("milestones.description.noAttachments") },
    send: (body, revision, handlers) => patch.mutate({ ref: m.id, revision, description: body }, handlers),
  });
  return (
    <Card aria-labelledby="description-title" data-testid="milestone-description">
      <Card.Header
        title={t("milestones.description")}
        titleId="description-title"
        action={
          canEdit && !editing ? (
            <Button size="sm" onClick={start}>
              {t("milestones.description.edit")}
            </Button>
          ) : undefined
        }
      />
      <Card.Body>
        {editing ? (
          <div data-testid="description-editor">
            <RichTextEditor profile="ticket" value={draft} onChange={setDraft} placeholder={t("milestones.description.placeholder")} attachments={false} />
            {conflict ? (
              <div className="milestone-conflict" role="alert" data-testid="description-conflict">
                <span>{t("milestones.description.conflict")}</span>
                <Button size="sm" onClick={() => { setConflict(false); setStartRevision(m.revision); }}>
                  {t("milestones.description.reload")}
                </Button>
              </div>
            ) : null}
            {problem ? (
              <p className="milestone-error" role="alert">
                {problem}
              </p>
            ) : null}
            <div className="milestone-actions">
              <Button variant="primary" disabled={patch.isPending || conflict || !changed} onClick={save}>
                {t("common.save")}
              </Button>
              <Button onClick={() => setEditing(false)}>{t("common.cancel")}</Button>
            </div>
          </div>
        ) : empty ? (
          <p className="muted">{t("milestones.description.empty")}</p>
        ) : (
          <ProjectPrRepo slug={slug}>
            <RichView body={m.description} className="prose" />
          </ProjectPrRepo>
        )}
      </Card.Body>
    </Card>
  );
}

/* The danger row: archive (a done or cancelled milestone; its tickets stay, it leaves the list) and delete (only a milestone
   that never had a ticket; the server says 409 `milestone_has_history` otherwise). */
function DangerRow({ milestone: m, slug, hasTickets }: { milestone: Milestone; slug: string; hasTickets: boolean }) {
  const { t } = useT();
  const navigate = useNavigate();
  const { toast, toastError } = useToast();
  const archive = useArchiveMilestone(slug);
  const remove = useDeleteMilestone(slug);
  const askArchive = useConfirm();
  const askDelete = useConfirm();
  const onError = (e: unknown) => (isConflict(e) ? toast(t("milestones.conflict")) : toastError(e));
  /* Delete is for a milestone that never had a ticket; the server refuses an archived one and one with history (409, said in words). */
  const deleteHint = m.archivedAt ? t("milestones.delete.archivedHint") : hasTickets ? t("milestones.delete.hasTicketsHint") : null;
  return (
    <div className="milestone-actions" role="group" aria-label={t("milestones.danger")} data-testid="milestone-danger">
      {m.archivedAt ? (
        <Button disabled={archive.isPending} onClick={() => archive.mutate({ ref: m.id, revision: m.revision, restore: true }, { onSuccess: () => toast(t("milestones.restored")), onError })}>
          {t("milestones.action.restore")}
        </Button>
      ) : askArchive.open ? (
        <ConfirmRow
          confirm={askArchive}
          question={t("milestones.archive.ask")}
          disabled={archive.isPending}
          onConfirm={() => archive.mutate({ ref: m.id, revision: m.revision }, { onSuccess: () => { toast(t("milestones.archived.done")); navigate(milestonesPath(slug)); }, onError })}
        />
      ) : (
        <>
          <Button ref={askArchive.trigger} disabled={isOpen(m.state)} aria-describedby={isOpen(m.state) ? "archive-hint" : undefined} onClick={askArchive.ask}>
            {t("milestones.action.archive")}
          </Button>
          {isOpen(m.state) ? (
            <span className="muted" id="archive-hint">
              {t("milestones.archive.hint")}
            </span>
          ) : null}
        </>
      )}
      {askDelete.open ? (
        <ConfirmRow
          confirm={askDelete}
          question={t("milestones.delete.ask")}
          disabled={remove.isPending}
          onConfirm={() => remove.mutate({ ref: m.id, revision: m.revision }, { onSuccess: () => { toast(t("milestones.deleted")); navigate(milestonesPath(slug)); }, onError })}
        />
      ) : (
        <>
          <Button variant="danger" ref={askDelete.trigger} disabled={deleteHint !== null} aria-describedby={deleteHint ? "delete-hint" : undefined} onClick={askDelete.ask}>
            {t("milestones.delete")}
          </Button>
          {deleteHint ? (
            <span className="muted" id="delete-hint" data-testid="delete-hint">
              {deleteHint}
            </span>
          ) : null}
        </>
      )}
    </div>
  );
}

/* CL-474: a Milestone's cards stack on a phone as they are (facts, description, counts, tickets); under 40rem only its frame changes: the app bar with the section dropdown replaces the header and the tabs. */
export default function MilestonePage() {
  return <MilestoneBody phone={usePageLayout()} />;
}

function MilestoneBody({ phone }: { phone: boolean }) {
  const { t } = useT();
  const { slug = "", ref = "" } = useParams();
  const { toast, toastError } = useToast();
  const feature = useMilestonesFeature(slug);
  const q = useMilestone(ref, feature.enabled);
  const progress = useMilestoneProgress(ref, feature.enabled);
  const patch = usePatchMilestone(slug);
  const m = q.data?.milestone;
  const counts = progress.data?.counts ?? EMPTY_COUNTS;
  if (feature.ready && !feature.enabled) return <NotFoundPage />;
  if (q.error instanceof ApiError && q.error.status === 404) return <NotFoundPage />;
  return (
    <main data-testid="page-milestone">
      <div className="page">
        {phone ? <ProjectBarOnly slug={slug} current="milestones" /> : <><ProjectTabs slug={slug} search="" current="milestones" /></>}
        {feature.failed && !feature.enabled ? (
          <Card.State role="alert" data-testid="milestones-feature-error">
            {t("milestones.featureError")}
          </Card.State>
        ) : q.isError ? (
          <Card.State role="alert">
            {t("milestones.loadError")}
          </Card.State>
        ) : m ? (
          <div className="milestone-grid">
            <MilestoneHeader milestone={m} counts={counts} slug={slug} />
            <Description milestone={m} slug={slug} />
            <CountsCard
              milestone={m}
              counts={counts}
              busy={patch.isPending}
              onDone={() => patch.mutate({ ref: m.id, revision: m.revision, state: "done" }, { onError: (e) => (isConflict(e) ? toast(t("milestones.conflict")) : toastError(e)) })}
            />
            <Insights />
            <TicketsCard milestone={m} slug={slug} />
            <DangerRow milestone={m} slug={slug} hasTickets={counts.scope > 0} />
          </div>
        ) : (
          <Card.State>{t("milestones.loading")}</Card.State>
        )}
      </div>
    </main>
  );
}
