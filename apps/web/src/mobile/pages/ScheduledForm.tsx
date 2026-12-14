/* The scheduled-task form on a phone (CL-497 S7): the desktop form's own state and fields (`useScheduledForm`, `FormFields`) in one column, with Save at the bottom. A member reads: no Save. */
import { useMemo } from "react";
import { ArchivedBanner, ProjectLookupError } from "../../components/board/ArchivedProject";
import { Button } from "../../components/primitives";
import { ScheduledMissing } from "../../components/MissingHint";
import { FormFields } from "../../components/scheduled/FormFields";
import { useScheduledForm } from "../../components/scheduled/useForm";
import { useT } from "../../i18n";
import { NO_ACTION, useAppBar } from "../appbar";
import { FormActions } from "../flow";
import "../phone.css";
import "../../components/board/board.css";
import "../../components/scheduled/scheduled.css";
import "./projectphone.css";
import "./scheduled-phone.css";

export default function ScheduledFormPhone() {
  const { t } = useT();
  const f = useScheduledForm();
  const { slug, project, list, editing, stored, conflict, problems, gone, heading, canSave, readOnly, save } = f;
  const title = useMemo(() => <>{heading}</>, [heading]);
  useAppBar({ title, action: NO_ACTION });
  if (project.state === "error") return <main data-testid="page-scheduled-form"><ProjectLookupError onRetry={project.retry} /></main>;
  if (project.state === "missing") return <main data-testid="page-scheduled-form"><div className="empty board-state"><span className="empty-title">{t("board.notFound.title")}</span><span className="empty-text">{t("scheduled.notFound")}</span></div></main>;
  return (
    <main className="page phone-scheduled" data-testid="page-scheduled-form" aria-label={heading}>
      {project.archived ? <ArchivedBanner project={project.archived} /> : null}
      <div className="phone-scheduled-form">
        {list.isPending && editing ? <p role="status">{t("scheduled.form.loading")}</p> : null}
        {gone ? <p role="alert">{t("scheduled.form.gone")}</p> : null}
        {stored?.proposedBy && stored.state === "draft" ? <p className="scheduled-hint" data-testid="scheduled-form-proposal">{t("scheduled.form.proposal", { name: stored.proposedBy })}</p> : null}
        {conflict ? <p className="scheduled-notice" role="alert" data-testid="scheduled-form-conflict">{t("scheduled.conflict")}</p> : null}
        {problems.length > 0 ? <ul role="alert" data-testid="scheduled-form-problems">{problems.map((m) => <li key={m} className="err-line">{m}</li>)}</ul> : null}
        {!gone ? (
          <>
            <FormFields f={f} />
            <FormActions label={heading} hint={<ScheduledMissing name={f.draft.name} instruction={f.draft.instruction} readOnly={readOnly} />}>
              <Button to={`/p/${slug}/scheduled`} data-testid="scheduled-cancel">{t("scheduled.form.cancel")}</Button>
              {readOnly ? null : <Button variant="primary" disabled={!canSave} onClick={save} data-testid="scheduled-save">{t("scheduled.form.save")}</Button>}
            </FormActions>
          </>
        ) : (
          <div className="scheduled-foot"><Button variant="ghost" to={`/p/${slug}/scheduled`}>{t("scheduled.task.back")}</Button></div>
        )}
      </div>
    </main>
  );
}
