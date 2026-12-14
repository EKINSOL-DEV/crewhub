/* The onboarding state (CL-43 O5a, services/api/.../api/routers/onboarding.py). Its bodies are not in types.ts: that file mirrors the
   contract models key by key (test_contracts), and `contracts/onboarding.py` is not one of those modules. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { onboardingKey } from "./keys";
import { useAuthed } from "./session";
import type { OnboardingResponse, OnboardingStep } from "./types";

export const STEP_NAMES = ["tools", "lead", "tailscale", "project", "tutorial", "inbox"] as const;
export type StepName = (typeof STEP_NAMES)[number];
export type StepState = "pending" | "done" | "skipped";

// StepFacts, OnboardingStep (the contract's StepOut) and OnboardingResponse are generated from the contract (CL-610.2). A step's `data`: the ids it refers to (the lead step: `action` and `lane`), never text.
export type { OnboardingResponse, OnboardingStep, StepFacts } from "./types";

const KEY = onboardingKey;

/** The wizard's state. Only an admin asks (the page and the dashboard notice are admin-only): `enabled` keeps a member from sending a request. */
export function useOnboarding(enabled: boolean) {
  return useQuery({ queryKey: KEY, queryFn: () => api.get<OnboardingResponse>("/api/onboarding"), enabled: useAuthed() && enabled, staleTime: 10_000 });
}

export function usePutStep() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ step, state }: { step: StepName; state: StepState }) => api.put<{ step: OnboardingStep }>(`/api/onboarding/steps/${step}`, { state }),
    onSettled: () => void qc.invalidateQueries({ queryKey: KEY }),
  });
}

/** Every step pending again; nothing outside the wizard changes (the server touches only `onboarding_steps` and its two meta keys). */
export function useRestartOnboarding() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<OnboardingResponse>("/api/onboarding/restart"),
    onSuccess: (data) => qc.setQueryData(KEY, data),
  });
}

export function useDismissOnboarding() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<OnboardingResponse>("/api/onboarding/dismiss"),
    onSuccess: (data) => qc.setQueryData(KEY, data),
  });
}

/** The first step still `pending`, in wizard order; null when none is. */
export function firstPending(steps: readonly OnboardingStep[]): StepName | null {
  return steps.find((s) => s.state === "pending")?.step ?? null;
}

/** `?step=` is only ever one of the six names; anything else is "not given". */
export function parseStep(value: string | null): StepName | null {
  return (STEP_NAMES as readonly string[]).includes(value ?? "") ? (value as StepName) : null;
}

/** Whether the wizard is still to be offered: some step pending and it was not put away. */
export function wizardOpen(data: OnboardingResponse | undefined): boolean {
  return !!data && data.dismissedAt === null && data.steps.some((s) => s.state === "pending");
}

/** The owner opens dispatch once the lead is up; `unitsConfirmed` is the owner's word that the two units run by hand. */
export function useOpenDispatch() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (unitsConfirmed: boolean) => api.put<{ step: OnboardingStep }>("/api/onboarding/dispatch", { enabled: true, unitsConfirmed }),
    onSettled: () => void qc.invalidateQueries({ queryKey: KEY }),
  });
}
