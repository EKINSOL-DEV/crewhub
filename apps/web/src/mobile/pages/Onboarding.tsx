/* CL-474 slice 10: the setup wizard (/onboarding) on a phone. ONE step per screen: the app bar names the wizard with "Step N of M · the step"
   (useAppBar), Skip stands in the app bar where the desktop frame has it, a thin step bar replaces the six chips, and Back and Continue stand at the bottom.
   The state, the steps, the saves and the notices are the desktop page's own (`useWizard`, `WizardNotices`); the step bodies are the same components, drawn
   in the phone flow: a shell command is not shown (the computer's own screen has it), the state of each tool is. */
import { useEffect, useMemo, useRef } from "react";
import { STEP_NAMES } from "../../api/onboarding";
import { Icon } from "../../components/Icon";
import { ContinueAsContext } from "../../components/onboarding/ownAction";
import { continueAs as continueOf } from "../../components/onboarding/primary";
import { Button, Card } from "../../components/primitives";
import { useWizard, WizardNotices } from "../../pages/Onboarding";
import { useAppBar } from "../appbar";
import { FormActions, PhoneFlow, StepBar, type StepState } from "../flow";

export function WizardPhone() {
  const w = useWizard();
  const { t, onboarding, put, steps, current, index, next, step, Body, move, go, assistantNamed, tutorialRunning, frame } = w;
  const how = step ? continueOf({ step: current, facts: step.facts, assistantNamed, tutorialRunning }) : "primary";
  const stepName = t(`onboarding.step.${current}`);
  const title = useMemo(() => <>{t("onboarding.title")}<small>{t("onboarding.phone.step", { n: index + 1, total: STEP_NAMES.length, name: stepName })}</small></>, [t, index, stepName]);
  /* The app bar holds one node; the click handler reads the page's latest `move` (it changes every render). */
  const latest = useRef(move);
  useEffect(() => { latest.current = move; });
  const busy = put.isPending;
  const skipLabel = t(how === "hidden" ? "onboarding.skipNow" : "onboarding.skip");
  const action = useMemo(() => <Button variant="ghost" size="sm" aria-disabled={busy || undefined} onClick={() => { if (!busy) void latest.current("skipped"); }}>{skipLabel}</Button>, [busy, skipLabel]);
  useAppBar({ title, action });

  if (onboarding.isPending) return <main className="page" role="status" data-testid="page-onboarding">{t("onboarding.loading")}</main>;
  if (onboarding.isError && !onboarding.data)
    return (
      <main className="page" data-testid="page-onboarding">
        <Card variant="notice" state="attention" role="alert">
          <Card.Body>
            <p className="notice-text"><span className="notice-title"><Icon name="alert" size="sm" />{t("onboarding.loadError")}</span></p>
            <div className="notice-actions"><Button size="sm" onClick={() => void onboarding.refetch()}>{t("onboarding.retry")}</Button></div>
          </Card.Body>
        </Card>
      </main>
    );
  const bar = STEP_NAMES.map((name) => {
    const state: StepState = name === current ? "current" : (steps.find((s) => s.step === name)?.state ?? "pending");
    return { name: t(`onboarding.step.${name}`), state };
  });
  const last = !next;
  return (
    <main className="page phone-flow" data-testid="page-onboarding" aria-label={t("onboarding.title")}>
      <StepBar label={t("onboarding.steps")} steps={bar} />
      <div ref={frame} data-testid="onboarding-frame" data-step={current}>
        <PhoneFlow value={true}>
          <ContinueAsContext.Provider value={how}>
          <section className="wizard-group" aria-labelledby="onboarding-step-title">
            <h1 className="phone-flow-title" id="onboarding-step-title">{stepName}</h1>
            {step ? <Body step={step} /> : null}
            <WizardNotices w={w} />
            <p className="hint" data-testid="frame-actions-hint">{t(how === "hidden" ? "onboarding.actions.hintSkip" : "onboarding.actions.hint")}</p>
          </section>
          </ContinueAsContext.Provider>
        </PhoneFlow>
      </div>
      <FormActions label={t("onboarding.steps")}>
        {index > 0 ? <Button icon={<Icon name="arrow-left" size="sm" />} aria-disabled={busy || undefined} onClick={() => { if (!busy) go(STEP_NAMES[index - 1]); }}>{t("onboarding.back")}</Button> : null}
        {how === "hidden" ? null : (
          <Button variant={how === "primary" ? "primary" : undefined} aria-disabled={busy || undefined} onClick={() => { if (!busy) void move("done"); }}>
            {busy ? <><span className="spinner" aria-hidden="true" />{t("onboarding.saving")}</> : <>{t(last ? "onboarding.finish" : "onboarding.continue")}{last ? null : <Icon name="arrow-right" size="sm" />}</>}
          </Button>
        )}
      </FormActions>
    </main>
  );
}
