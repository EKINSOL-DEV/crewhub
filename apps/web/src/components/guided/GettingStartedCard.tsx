/* CL-419 slice 3 (CL-413 question C), CL-610.16: "Getting started". After "Later" on the guided road the five steps stay here, done / next, until the first task is given; one button goes back to
   the road. ONE component for both places that draw it: the desktop sidebar (`layout="side"`, a section of the rail) and the phone's Home (`layout="card"`, a Card). The rule that shows it is
   `useRoadProgress().visible` (the desktop app's owner who chose "Later" and has not given the first task), the same for both; it has no dismiss button. The Chip variant chip-step in its rail
   list (`chip-steps-rail`), Button, Card; nothing else. */
import { useT } from "../../i18n";
import { Button, Card, Chip } from "../primitives";
import { ROAD_STEPS } from "./GuidedRoad";
import { useRoadProgress } from "./useRoadProgress";

export function GettingStartedCard({ layout }: Readonly<{ layout: "side" | "card" }>) {
  const { t } = useT();
  const progress = useRoadProgress();
  if (!progress.visible) return null;
  const steps = (
    <ol className={layout === "side" ? "chip-steps chip-steps-rail chip-steps-dense" : "chip-steps chip-steps-rail"}>
      {ROAD_STEPS.map((step, i) => (
        <li key={step}>
          <Chip.Step state={progress.done[step] ? "done" : step === progress.current ? "current" : "pending"} number={i + 1}>{t(`guided.rail.step.${step}`)}</Chip.Step>
        </li>
      ))}
    </ol>
  );
  const next = <Button size="sm" variant="primary" to="/start" data-testid="getting-started-continue">{t("guided.side.continue")}</Button>;
  if (layout === "card") {
    return (
      <Card as="section" aria-labelledby="getting-started-title" data-testid="getting-started">
        <Card.Header title={t("guided.rail.title")} titleId="getting-started-title" />
        <Card.Body>
          {steps}
          {next}
        </Card.Body>
      </Card>
    );
  }
  return (
    <nav className="sidebar-section getting-started" aria-label={t("guided.rail.label")} data-testid="getting-started">
      <p className="eyebrow side-label">{t("guided.rail.title")}</p>
      {steps}
      {next}
    </nav>
  );
}
