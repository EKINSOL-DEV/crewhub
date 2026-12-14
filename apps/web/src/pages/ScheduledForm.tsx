/* /p/:slug/scheduled/new and /p/:slug/scheduled/:id/edit (CL-497 S6): the form of a scheduled task: name, agent (a lead, or a builder lane), the schedule (the server's closed forms: a kind plus a number, a
   quarter-hour time, a day), the request, what a run may make, the state. A template fills it (`?template=daily`); a lead's proposal opens here as a draft. ONLY the admin's Save writes (POST, or PUT with
   the version read); a member reads. State and fields are `components/scheduled/useForm` and `FormFields` (the phone page shares them, CL-474). */
import { ProjectTabs } from "../components/board/ProjectHeader";
import { Crumbs } from "../components/Crumbs";
import { useProjectPageCrumbs } from "../components/projectCrumbs";
import { ArchivedBanner, ProjectLookupError } from "../components/board/ArchivedProject";
import { Button } from "../components/primitives";
import { ScheduledMissing } from "../components/MissingHint";
import { FormFields } from "../components/scheduled/FormFields";
import { useScheduledForm } from "../components/scheduled/useForm";
import { ProjectNotFound } from "../components/ProjectNotFound";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import ScheduledFormPhone from "../mobile/pages/ScheduledForm";
import "../components/board/board.css";
import "../components/scheduled/scheduled.css";

/* CL-474: under 40rem the phone view (src/mobile) shows the same form in one column; the desktop page below is unchanged. */
export default function ScheduledFormPage() {
  return usePageLayout() ? <ScheduledFormPhone /> : <DesktopForm />;
}

/* CL-610.11: the foot reads Cancel, what is still missing, Save (the ghost Cancel first and the one primary last, as every other form). A small component of its own, with the same
   buttons, handlers and test ids the page drew inline, so the long page function below keeps its shape. */
function ScheduledFoot({ f }: Readonly<{ f: ReturnType<typeof useScheduledForm> }>) {
  const { t } = useT();
  return (
    <div className="scheduled-foot">
      <Button variant="ghost" to={`/p/${f.slug}/scheduled`} data-testid="scheduled-cancel">{t("scheduled.form.cancel")}</Button>
      <ScheduledMissing name={f.draft.name} instruction={f.draft.instruction} readOnly={f.readOnly} />
      {f.readOnly ? null : <Button variant="primary" disabled={!f.canSave} onClick={f.save} data-testid="scheduled-save">{t("scheduled.form.save")}</Button>}
    </div>
  );
}

function DesktopForm() {
  const { t } = useT();
  const f = useScheduledForm();
  const { slug, project, list, editing, stored, conflict, problems, gone, heading } = f;
  const crumbs = useProjectPageCrumbs(slug, { label: t("scheduled.page"), path: `/p/${slug}/scheduled` }, heading);
  return (
    <main data-testid="page-scheduled-form">
      <div className="page">
        {project.state === "missing" ? (
          <ProjectNotFound text={t("scheduled.notFound")} />
        ) : project.state === "error" ? (
          <ProjectLookupError onRetry={project.retry} />
        ) : (
          <>
            <ProjectTabs slug={slug} search="" current="scheduled" archived={project.archived} />
            {project.archived ? <ArchivedBanner project={project.archived} /> : null}
            <section className="scheduled-form" aria-label={heading}>
              <Crumbs items={crumbs} />
              <h1 className="scheduled-name">{heading}</h1>
              {list.isPending && editing ? <p role="status">{t("scheduled.form.loading")}</p> : null}
              {gone ? <p role="alert">{t("scheduled.form.gone")}</p> : null}
              {stored?.proposedBy && stored.state === "draft" ? <p className="scheduled-hint" data-testid="scheduled-form-proposal">{t("scheduled.form.proposal", { name: stored.proposedBy })}</p> : null}
              {conflict ? <p className="scheduled-notice" role="alert" data-testid="scheduled-form-conflict">{t("scheduled.conflict")}</p> : null}
              {problems.length > 0 ? <ul role="alert" data-testid="scheduled-form-problems">{problems.map((m) => <li key={m} className="err-line">{m}</li>)}</ul> : null}
              {!gone ? (
                <>
                  <FormFields f={f} />
                  <ScheduledFoot f={f} />
                </>
              ) : null}
            </section>
          </>
        )}
      </div>
    </main>
  );
}
