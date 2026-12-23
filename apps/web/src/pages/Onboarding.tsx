/* /onboarding (admin): the setup wizard (CL-43 O5b, PLAN-onboarding §2.2, §2.3). Six steps in one Card (`card-wizard`); the server holds the
   state (`GET /api/onboarding`, `PUT /api/onboarding/steps/{step}`), so a reload resumes where the admin was: the viewed step is in the
   URL (`?step=`, one of the six names, else the first step still pending). Continue marks the step done (a step that is not ready is
   refused by the server and its reasons are shown here), Skip marks it skipped, Back only changes what is viewed. The bodies of the
   steps are in components/onboarding/steps.tsx. A member sees the forbidden state and no request is made. */
import { useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { ApiError, failureKey } from "../api/client";
import { firstPending, parseStep, STEP_NAMES, useOnboarding, usePutStep, type OnboardingStep, type StepName } from "../api/onboarding";
import { Icon, type IconName } from "../components/Icon";
import { Frame } from "../components/onboarding/Frame";
import { BODIES } from "../components/onboarding/steps";
import { Button, Card } from "../components/primitives";
import AdminOnly from "../components/settings/AdminOnly";
import { useSetupStatus } from "../api/setup";
import { openRun, useTutorial } from "../api/tutorial";
import { continueAs } from "../components/onboarding/primary";
import { useT } from "../i18n";
import { usePhoneFlow } from "../mobile/flow";
import { usePageLayout } from "../mobile/layout";
import { WizardPhone } from "../mobile/pages/Onboarding";

export default function OnboardingPage() {
  const phone = usePageLayout(); // CL-474: the phone view (src/mobile) follows the same wizard state
  return (
    <AdminOnly>
      {phone ? <WizardPhone /> : <Wizard />}
    </AdminOnly>
  );
}

/* The sentences that name a command say it without the command on a phone (the computer's own screen has it). */
const PHONE_WORDS = new Set(["no_report", "lead_not_started"]);

/* CL-610.11: "Not ready yet" on a step that can be skipped is the kit's calm notice (stalled: dashed, quiet, the ring the lead step's own "not ready" notice uses); only a
   REFUSED Continue keeps the attention look and its alert icon. */
const noticeIcon = (refused: boolean): IconName => (refused ? "alert" : "ring");

export function Missing({ codes, refused }: { codes: readonly string[]; refused: boolean }) {
  const { t } = useT();
  const phone = usePhoneFlow();
  /* CL-303: while the assistant is not named yet the naming form IS the next thing to do: no "not ready" notice before the person did anything. */
  const unnamed = useSetupStatus().data?.leadChosen === false;
  if (codes.length === 0 || (unnamed && !refused && codes.every((c) => c === "no_inbox_lead"))) return null;
  const body = (
    <Card.Body>
      <p className="notice-text">
        <span className="notice-title"><Icon name={noticeIcon(refused)} size="sm" />{t(refused ? "onboarding.notReady.refused" : "onboarding.notReady")}</span>
        {codes.map((c) => <span className="notice-hint" key={c}>{t(phone && PHONE_WORDS.has(c) ? `onboarding.missing.${c}.phone` : `onboarding.missing.${c}`)}</span>)}
        <span className="notice-hint">{t("onboarding.notReady.hint")}</span>
      </p>
    </Card.Body>
  );
  /* Two nodes, not one that swaps its role: a refusal is an alert of its own and is announced as one. */
  return refused
    ? <Card variant="notice" state="attention" role="alert" data-testid="step-refused">{body}</Card>
    : <Card variant="notice" state="stalled" role="status" data-testid="step-not-ready">{body}</Card>;
}

/* The wizard's state and actions, shared by the desktop page below and the phone view (src/mobile/pages/Onboarding): same queries, same steps, same saves. */
export function useWizard() {
  const { t } = useT();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const onboarding = useOnboarding(true);
  const put = usePutStep();
  const [refused, setRefused] = useState<{ step: StepName; codes: string[] } | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const assistantNamed = useSetupStatus().data?.leadChosen !== false; // CL-341: before the assistant is named, naming it is the one primary action
  const tutorialRunning = openRun(useTutorial(params.get("step") === "tutorial").data) !== null;
  /* Finish (or Skip) on the last step with other steps still pending: the server closes the setup only when none is pending, so the
     wizard says which are open (Go to / Skip each) instead of leaving for the dashboard; it leaves once the server says it is finished. */
  const [finishing, setFinishing] = useState(false);
  const frame = useRef<HTMLDivElement>(null);
  const loaded = onboarding.data !== undefined;
  const steps: readonly OnboardingStep[] = onboarding.data?.steps ?? [];
  const requested = parseStep(params.get("step"));
  const project = params.get("project");
  const stepParams = (step: StepName): Record<string, string> => project ? { step, project } : { step };
  const current: StepName = requested ?? firstPending(steps) ?? STEP_NAMES[0];
  const index = STEP_NAMES.indexOf(current);
  const viewed = useRef<StepName | null>(null);

  /* Without a ?step= the first pending step is put into the URL once the state is known, so a later change on the server (another admin,
     an event) never moves the view under the user's hands. */
  useEffect(() => {
    if (loaded && !requested) setParams(stepParams(firstPending(steps) ?? STEP_NAMES[0]), { replace: true });
  }, [loaded, requested]); // eslint-disable-line react-hooks/exhaustive-deps
  /* Focus goes to the heading when the viewed step changes (a removed button must never leave focus on the page), never on the first load. */
  useEffect(() => {
    if (!loaded) return;
    if (viewed.current === null) {
      viewed.current = current;
      return;
    }
    if (viewed.current === current) return;
    viewed.current = current;
    const title = frame.current?.querySelector<HTMLElement>("#onboarding-step-title");
    if (title) {
      title.tabIndex = -1;
      title.focus();
    }
  }, [current, loaded]);

  useEffect(() => {
    if (finishing && onboarding.data?.completedAt) navigate("/");
  }, [finishing, onboarding.data?.completedAt, navigate]);

  const step = steps.find((s) => s.step === current);
  const Body = BODIES[current];
  const go = (to: StepName) => {
    setFinishing(false);
    setRefused(null);
    setSaveError(null);
    setParams(stepParams(to));
  };
  const next = STEP_NAMES[index + 1];

  async function move(state: "done" | "skipped") {
    setRefused(null);
    setSaveError(null);
    try {
      await put.mutateAsync({ step: current, state });
      if (next) go(next);
      else if (steps.some((s) => s.step !== current && s.state === "pending")) setFinishing(true);
      else navigate("/");
    } catch (error) {
      const detail = error instanceof ApiError && error.code === "step_not_ready" ? (error.detail as { missing?: unknown } | null)?.missing : null;
      if (Array.isArray(detail)) setRefused({ step: current, codes: detail.filter((c): c is string => typeof c === "string") });
      else setSaveError(failureKey(error, "onboarding.saveError")); // a network error, a 403, a 500: said, never swallowed
    }
  }
  /* What stands in the way: what the server just refused (while that is still true for THIS step), else the step's live facts while it is
     still to do. A step that is skipped or done shows nothing. */
  const openSteps = finishing ? steps.filter((s) => s.state === "pending") : [];
  async function skipOpen(name: StepName) {
    setSaveError(null);
    try {
      await put.mutateAsync({ step: name, state: "skipped" });
    } catch (error) {
      setSaveError(failureKey(error, "onboarding.saveError"));
    }
  }
  /* A fresh host report can replace no_report with a different unmet requirement. An old refusal
     must never cover the new facts just because the step is still pending. */
  const refusedHere = refused && refused.step === current && step && !step.facts.ready
    && refused.codes.every((code) => step.facts.missing.includes(code)) ? refused.codes : [];
  const shown = refusedHere.length > 0 ? refusedHere : step && step.state === "pending" ? step.facts.missing : [];

  return { t, onboarding, put, steps, current, index, next, step, Body, go, move, skipOpen, refusedHere, shown, openSteps, saveError, assistantNamed, tutorialRunning, frame };
}

/* What stands in the way and what is still open, as notices (the desktop frame and the phone view show the same ones). */
export function WizardNotices({ w }: { w: ReturnType<typeof useWizard> }) {
  const { t, put, refusedHere, shown, openSteps, saveError, go, skipOpen } = w;
  return (
    <>
      <Missing codes={shown} refused={refusedHere.length > 0} />
      {openSteps.length > 0 ? (
        <Card variant="notice" state="attention" role="status" data-testid="finish-open">
          <Card.Body>
            <p className="notice-text">
              <span className="notice-title"><Icon name="alert" size="sm" />{t("onboarding.finish.open.title")}</span>
              <span className="notice-hint">{t("onboarding.finish.open.text")}</span>
            </p>
            <ul className="checklist-items">
              {openSteps.map((s) => (
                <li key={s.step} data-state="pending" data-testid={`finish-open-${s.step}`}>
                  <Icon name="ring" />
                  <span>
                    {t(`onboarding.step.${s.step}`)}
                    <span className="item-action">
                      <Button size="sm" onClick={() => go(s.step)}>{t("onboarding.finish.goTo")}<span className="sr-only"> {t(`onboarding.step.${s.step}`)}</span></Button>{" "}
                      <Button size="sm" variant="ghost" disabled={put.isPending} onClick={() => void skipOpen(s.step)}>{t("onboarding.skip")}<span className="sr-only"> {t(`onboarding.step.${s.step}`)}</span></Button>
                    </span>
                  </span>
                </li>
              ))}
            </ul>
          </Card.Body>
        </Card>
      ) : null}
      {saveError ? <Card variant="notice" state="attention" role="alert" data-testid="step-save-error"><Card.Body><p className="notice-text"><span className="notice-title"><Icon name="alert" size="sm" />{t(saveError)}</span></p></Card.Body></Card> : null}
    </>
  );
}

function Wizard() {
  const w = useWizard();
  const { t, onboarding, put, steps, current, index, next, step, Body, go, move, assistantNamed, tutorialRunning, frame } = w;
  if (onboarding.isPending)
    return <p className="page" role="status" data-testid="page-onboarding">{t("onboarding.loading")}</p>;
  if (onboarding.isError && !onboarding.data)
    return (
      <section className="page" data-testid="page-onboarding">
        <Card variant="notice" state="attention" role="alert">
          <Card.Body>
            <p className="notice-text"><span className="notice-title"><Icon name="alert" size="sm" />{t("onboarding.loadError")}</span></p>
            <div className="notice-actions"><Button size="sm" onClick={() => void onboarding.refetch()}>{t("onboarding.retry")}</Button></div>
          </Card.Body>
        </Card>
      </section>
    );

  return (
    <section className="page" data-testid="page-onboarding" aria-label={t("onboarding.title")}>
      <header className="page-header">
        <div>
          <p className="eyebrow">{t("onboarding.eyebrow")}</p>
          <h1 className="page-title">{t("onboarding.title")}</h1>
          <p className="page-sub">{t("onboarding.sub")}</p>
        </div>
      </header>
      <div ref={frame}>
        <Frame
          steps={steps}
          current={current}
          busy={put.isPending}
          last={!next}
          continueAs={step ? continueAs({ step: current, facts: step.facts, assistantNamed, tutorialRunning }) : "primary"}
          onGo={go}
          onBack={index > 0 ? () => go(STEP_NAMES[index - 1]) : undefined}
          onSkip={() => void move("skipped")}
          onContinue={() => void move("done")}
          notice={<WizardNotices w={w} />}
        >
          {step ? <Body step={step} /> : null}
        </Frame>
      </div>
    </section>
  );
}
