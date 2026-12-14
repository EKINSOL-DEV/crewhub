/* The tutorial (CL-43 O8a, services/api/.../api/routers/tutorial.py). Not in types.ts for the reason `onboarding.ts` gives: the
   contract is not one of the mirrored modules. The run is derived on the server from what a person did on the sample tickets. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { ticketListKeys, boardKeys, projectKeys, onboardingKey, tutorialKey } from "./keys";
import { useAuthed } from "./session";
import type { TutorialResponse, TutorialRun } from "./types";

export const TUTORIAL_STEPS = ["seen", "planned", "comment", "create", "done"] as const;
export type TutorialStepId = (typeof TUTORIAL_STEPS)[number];

// TutorialRun and TutorialResponse are generated from the contract (CL-610.2).
export type { TutorialResponse, TutorialRun } from "./types";

export const TUTORIAL_KEY = tutorialKey;

/** Only an admin asks (the routes are admin-only): `enabled` keeps a member from sending a request. */
export function useTutorial(enabled: boolean) {
  return useQuery({ queryKey: TUTORIAL_KEY, queryFn: () => api.get<TutorialResponse>("/api/tutorial"), enabled: useAuthed() && enabled, staleTime: 5_000 });
}

function useRunMutation(call: () => Promise<TutorialResponse>) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: call,
    onSuccess: (data) => qc.setQueryData(TUTORIAL_KEY, data),
    /* a run starting or going changes the projects, the board and the wizard's facts */
    onSettled: () => { for (const key of [projectKeys.all, onboardingKey, boardKeys.all, ticketListKeys.all]) void qc.invalidateQueries({ queryKey: key }); },
  });
}
export const useStartTutorial = () => useRunMutation(() => api.post<TutorialResponse>("/api/tutorial"));
/** The starter opened the sample ticket (line 1). */
export const useSeenTutorial = () => useRunMutation(() => api.post<TutorialResponse>("/api/tutorial/seen"));
export const useRemoveTutorial = () => useRunMutation(() => api.del<TutorialResponse>("/api/tutorial"));

/** The open run, or null (none yet, or removed). */
export function openRun(data: TutorialResponse | undefined): TutorialRun | null {
  return data?.run && data.run.removedAt === null ? data.run : null;
}
