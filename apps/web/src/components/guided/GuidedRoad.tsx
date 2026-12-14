/* CL-419: the frame of the guided road (desktop app): the rail of five steps and the one card. `current` is the step the person is on; the steps before it are done.
   Only layout and a list: the card, buttons, chips and fields inside are primitives. The rail's words are i18n keys (`guided.rail.*`). */
import type { ReactNode } from "react";
import { useT } from "../../i18n";
import { Chip } from "../primitives";
import { PhoneScreen, usePhoneFlow } from "../../mobile/flow";
import { useBrand } from "../../state/brand";
import "./guided.css";

export const ROAD_STEPS = ["account", "assistant", "trust", "lead", "task"] as const;
export type RoadStep = (typeof ROAD_STEPS)[number];
/** Minutes left when a step starts (the design's own words: "about 5 minutes" at the first, less after each). */
const MINUTES: Record<RoadStep, number> = { account: 5, assistant: 4, trust: 3, lead: 2, task: 1 };

/** The rail (Chip variant chip-step, list modifier chip-steps-rail) and the card. `detail` carries what a done step knows (a name). Below 40rem the rail gives way to the plain chip-steps row above the card. */
export function GuidedRoad({ current, detail, children }: { current: RoadStep; detail?: Partial<Record<RoadStep, string>>; children: ReactNode }) {
  const { t } = useT();
  const { subtitle, markStyle } = useBrand();
  const at = ROAD_STEPS.indexOf(current);
  const stateOf = (i: number) => (i < at ? "done" : i === at ? "current" : "pending");
  /* CL-474: on a phone the road is one step per screen: the app bar names it with "Step N of M", a thin bar replaces the rail and the row of chips. */
  if (usePhoneFlow())
    return (
      <div data-testid="guided-road" data-step={current}>
        <PhoneScreen title={t("onboarding.title")} sub={t("onboarding.phone.step", { n: at + 1, total: ROAD_STEPS.length, name: t(`guided.rail.step.${current}`) })} stepLabel={t("guided.rail.label")} steps={ROAD_STEPS.map((step, i) => ({ name: t(`guided.rail.step.${step}`), state: stateOf(i) }))}>
          {children}
        </PhoneScreen>
      </div>
    );
  return (
    <div className="guided" data-testid="guided-road" data-step={current}>
      <aside className="guided-rail" aria-label={t("guided.rail.label")}>
        <div className="login-brand">
          <span className="brand-mark" aria-hidden="true" style={markStyle} />
          <span className="login-brand-text">
            {t("app.name")}
            {subtitle ? <span className="brand-sub">{subtitle}</span> : null}
          </span>
        </div>
        <div>
          <p className="eyebrow">{t("guided.rail.title")}</p>
          <p className="hint">{t("guided.rail.minutes", { n: MINUTES[current] })}</p>
        </div>
        <ol className="chip-steps chip-steps-rail" aria-label={t("guided.rail.label")}>
          {ROAD_STEPS.map((step, i) => (
            <li key={step} data-testid={`guided-step-${step}`}>
              <Chip.Step state={stateOf(i)} number={i + 1} sub={i < at ? (detail?.[step] ?? t("guided.rail.done")) : i === at ? t("guided.rail.here") : t(`guided.rail.hint.${step}`)}>
                {t(`guided.rail.step.${step}`)}
              </Chip.Step>
            </li>
          ))}
        </ol>
      </aside>
      <main className="guided-main">
        <ol className="chip-steps guided-row" aria-label={t("guided.rail.label")}>
          {ROAD_STEPS.map((step, i) => <li key={step}><Chip.Step state={stateOf(i)} number={i + 1}>{t(`guided.rail.step.${step}`)}</Chip.Step></li>)}
        </ol>
        {children}
      </main>
    </div>
  );
}
