/* The wizard's tutorial step (CL-43 O8a, PLAN-onboarding §5): start a sample project whose tickets reach no agent, play in it with the
   checklist, then finish or remove it. Every button is one request; the checklist itself lives on the sample project's pages. */
import { openRun, useRemoveTutorial, useStartTutorial, useTutorial, type TutorialResponse } from "../../api/tutorial";
import { useT } from "../../i18n";
import { ApiError } from "../../api/client";
import { Icon } from "../Icon";
import { Button, Card } from "../primitives";
import type { StepBodyProps } from "./steps";

export function TutorialStep(_props: StepBodyProps) {
  const { t } = useT();
  const tutorial = useTutorial(true);
  const start = useStartTutorial();
  const remove = useRemoveTutorial();
  const run = openRun(tutorial.data);
  const data: TutorialResponse | undefined = tutorial.data;
  const error = start.error ?? remove.error;
  const busy = start.isPending || remove.isPending;
  return (
    <div className="wizard-group" data-testid="step-body-tutorial">
      <p className="wizard-lead">{t("onboarding.tutorial.text")}</p>
      <Card variant="notice" data-testid="tutorial-notice">
        <Card.Body>
          <p className="notice-text">
            <span className="notice-title">{t("onboarding.tutorial.safe.title")}</span>
            <span className="notice-hint">{t("onboarding.tutorial.safe.text")}</span>
          </p>
        </Card.Body>
      </Card>
      {tutorial.isError ? <p role="alert">{t("onboarding.tutorial.loadError")}</p> : null}
      {error ? <p role="alert" data-testid="tutorial-error">{t(error instanceof ApiError && error.code !== "network" ? `error.${error.code}` : "onboarding.tutorial.failed")}</p> : null}
      <div className="wizard-group">
        {!run ? (
          <div>
            <Button variant="primary" disabled={busy || tutorial.isPending} onClick={() => start.mutate()} icon={<Icon name="plus" size="sm" />}>
              {t(data?.run ? "onboarding.tutorial.again" : "onboarding.tutorial.start")}
            </Button>
          </div>
        ) : (
          <>
            <p className="wizard-lead" role="status">{t(run.complete ? "onboarding.tutorial.complete" : "onboarding.tutorial.running", { count: run.steps.filter((s) => s.done).length, total: run.steps.length })}</p>
            <div className="wizard-actions">
              <div>
              <Button to={`/p/${run.projectSlug}`} icon={<Icon name="arrow-right" size="sm" />}>{t("onboarding.tutorial.open")}</Button>
              <Button variant="ghost" disabled={busy} onClick={() => remove.mutate()}>{t("onboarding.tutorial.remove")}</Button>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
