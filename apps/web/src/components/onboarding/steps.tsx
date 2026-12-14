/* The bodies of the wizard's steps (CL-43 O5b): one component per step, looked up by name. One entry of `BODIES` per step. A body receives the step and renders only its content: the frame owns Back, Skip and Continue. */
import type { ComponentType } from "react";
import type { OnboardingStep, StepName } from "../../api/onboarding";
import { EnvironmentStep } from "./EnvironmentStep";
import { ProjectStep } from "./ProjectStep";
import { InboxStep } from "./InboxStep";
import { LeadStep } from "./LeadStep";
import { TailscaleStep } from "./TailscaleStep";
import { TutorialStep } from "./TutorialStep";

export interface StepBodyProps { step: OnboardingStep }

export const BODIES: Record<StepName, ComponentType<StepBodyProps>> = {
  tools: EnvironmentStep,
  lead: LeadStep,
  tailscale: TailscaleStep,
  project: ProjectStep,
  tutorial: TutorialStep,
  inbox: InboxStep,
};
