/* The first-project step (CL-43 O7): the way to the New project wizard, and, once a project exists, the machine's check of ITS folders (the
   first project that is not the Inbox) so the step shows whether the machine can start an agent there. No second project form: the wizard
   is the form. The frame owns Back, Skip and Continue. */
import { useSearchParams } from "react-router-dom";
import { editSetupProject, fromSetupQuery } from "./projectLinks";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Button, Card } from "../primitives";
import { FolderChecks } from "../settings/projects/FolderChecks";
import { useAdminProjects } from "../../api/projects";
import { CommandsOnComputer } from "../../mobile/flow";
import type { StepBodyProps } from "./steps";

export function ProjectStep({ step }: StepBodyProps) {
  const { t } = useT();
  const projects = useAdminProjects(false);
  const [params] = useSearchParams();
  const selected = params.get("project");
  /* The server's own fact decides whether there is a project (`no_project`); the list only says which one to show. */
  const none = step.facts.missing.includes("no_project");
  const available = (projects.data?.projects ?? []).filter((p) => p.slug !== "inbox");
  const first = none ? undefined : available.find((p) => p.slug === selected) ?? available[0];
  /* `isLoading`, not `isPending`: a query that is not enabled (a non-admin) stays pending for ever and must not say "Looking up…" for ever. */
  const waiting = !none && projects.isLoading;
  if (!none && projects.isError)
    return (
      <div className="wizard-group" data-testid="step-body-project" data-state={step.state}>
        <Card variant="notice" state="attention" role="alert">
          <Card.Body>
            <p className="notice-text"><span className="notice-title"><Icon name="alert" size="sm" />{t("onboarding.project.loadError")}</span></p>
            <div className="notice-actions"><Button size="sm" onClick={() => void projects.refetch()}>{t("wizard.lead.retry")}</Button></div>
          </Card.Body>
        </Card>
      </div>
    );
  return (
    <div className="wizard-group" data-testid="step-body-project" data-state={step.state}>
      {waiting ? <p className="wizard-lead" role="status">{t("onboarding.project.loading")}</p> : <p className="wizard-lead">{t(first ? "onboarding.project.have" : "onboarding.project.text", { name: first?.name ?? "" })}</p>}
      {first && !first.rootFolder ? (
        <div className="wizard-group">
          <p className="hint">{t("onboarding.project.noRoot")}</p>
          <div><Button size="sm" to={editSetupProject(first.slug)}>{t("project.folderCheck.edit")}</Button></div>
        </div>
      ) : null}
      {first ? <><FolderChecks slug={first.slug} id="onboarding-folders" setup /><CommandsOnComputer /></> : null}
      {waiting ? null : <div>
        <Button variant={none ? "primary" : undefined} to={`/settings/projects/new${fromSetupQuery(first?.slug)}`} icon={<Icon name="plus" size="sm" />}>{t(first ? "onboarding.project.another" : "onboarding.project.create")}</Button>
      </div>}
    </div>
  );
}
