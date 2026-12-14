/* The wizard's frame (CL-43 O5b): the Card variant `card-wizard` with the six step chips in its header, the step's body, and the
   actions Back, Skip and Continue. A composition of the primitives (Card, Chip.Step, Button); no state of its own: the page owns what
   is viewed and what is saved. Done and skipped steps are links back to them. */
import type { FormEvent, ReactNode } from "react";
import { STEP_NAMES, type OnboardingStep, type StepName } from "../../api/onboarding";
import { ContinueAsContext } from "./ownAction";
import type { ContinueAs } from "./primary";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Button, Card, Chip } from "../primitives";

export interface FrameProps {
  steps: readonly OnboardingStep[];
  current: StepName;
  busy: boolean;
  onGo: (step: StepName) => void;
  onBack?: () => void;
  onSkip: () => void;
  onContinue: () => void;
  /** Continue's label: "Continue", or "Finish" on the last step. */
  last: boolean;
  /** CL-341: how Continue looks (`primary`, quiet `secondary`, or `hidden` while the step has its own action: Skip then reads "Skip for now"). */
  continueAs?: ContinueAs;
  /** What stands in the way, as sentences (the step's facts, or what a refused Continue said). */
  notice?: ReactNode;
  children: ReactNode;
}

export function Frame({ steps, current, busy, onGo, onBack, onSkip, onContinue, last, continueAs = "primary", notice, children }: FrameProps) {
  const { t } = useT();
  const index = STEP_NAMES.indexOf(current);
  const stateOf = (step: StepName) => steps.find((s) => s.step === step)?.state ?? "pending";
  function submit(e: FormEvent) {
    e.preventDefault();
    if (!busy) onContinue();
  }
  return (
    <Card as="form" variant="wizard" aria-labelledby="onboarding-step-title" onSubmit={submit} noValidate aria-busy={busy || undefined} data-testid="onboarding-frame" data-step={current}>
      <Card.Header
        titleId="onboarding-step-title"
        titleClassName="wizard-title"
        title={<><span>{t(`onboarding.step.${current}`)}</span><span className="wizard-count">{t("onboarding.count", { n: index + 1, total: STEP_NAMES.length })}</span></>}
      >
        <ol className="chip-steps" aria-label={t("onboarding.steps")}>
          {STEP_NAMES.map((step, i) => {
            const state = step === current ? "current" : stateOf(step);
            return (
              <li key={step}>
                <Chip.Step state={state} number={i + 1} href={`?step=${step}`} onSelect={step !== current ? () => { if (!busy) onGo(step); } : undefined}>
                  {t(`onboarding.step.${step}`)}
                </Chip.Step>
              </li>
            );
          })}
        </ol>
      </Card.Header>
      <div className="wizard-body">
        <ContinueAsContext.Provider value={continueAs}>{children}</ContinueAsContext.Provider>
        {notice}
        <p className="hint" data-testid="frame-actions-hint">{t(continueAs === "hidden" ? "onboarding.actions.hintSkip" : "onboarding.actions.hint")}</p>
      </div>
      <div className="wizard-actions">
        <div>
          {onBack ? <Button icon={<Icon name="arrow-left" size="sm" />} aria-disabled={busy || undefined} onClick={() => { if (!busy) onBack(); }}>{t("onboarding.back")}</Button> : null}
        </div>
        <div>
          <Button variant="ghost" aria-disabled={busy || undefined} onClick={() => { if (!busy) onSkip(); }}>{t(continueAs === "hidden" ? "onboarding.skipNow" : "onboarding.skip")}</Button>
          {continueAs === "hidden" ? null : (
            <Button variant={continueAs === "primary" ? "primary" : undefined} type="submit" aria-disabled={busy || undefined}>
              {busy ? <><span className="spinner" aria-hidden="true" />{t("onboarding.saving")}</> : <>{t(last ? "onboarding.finish" : "onboarding.continue")}{last ? null : <Icon name="arrow-right" size="sm" />}</>}
            </Button>
          )}
        </div>
      </div>
    </Card>
  );
}
