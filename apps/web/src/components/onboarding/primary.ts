/* CL-341: ONE obvious action per state on every setup page. The frame's Continue is the primary button only when it is the thing to press; while the step
   has an action of its own (name the assistant, start the tutorial, make the project's lead...) that action is primary and Continue is quiet or absent.
   Pure and tested; the page and the frame only draw what this says. */
import type { OnboardingStep, StepName } from "../../api/onboarding";

export type ContinueAs = "primary" | "secondary" | "hidden";

export function continueAs(o: { step: StepName; facts: OnboardingStep["facts"]; assistantNamed: boolean; tutorialRunning: boolean }): ContinueAs {
  if (o.step === "lead" && !o.assistantNamed) return "hidden"; // "Name my assistant" is the action; the frame offers only "Skip for now"
  if (o.step === "tutorial") return o.tutorialRunning ? "primary" : "secondary"; // "Start the tutorial" is primary until there is a run
  return o.facts.ready ? "primary" : "secondary"; // Continue is primary exactly when the server would accept it
}
