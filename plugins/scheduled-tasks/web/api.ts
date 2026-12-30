/* The scheduled-tasks router's api module (the project's Scheduled tab, CL-497 S6): its paths, its keys and what its writes refresh. Keys: ["scheduled", slug] (the list with its settings, proposals, zone and brake: one request) and
   ["scheduled", slug, "runs", id]. Read: any signed-in person. Write: owner and admins (the server enforces it). Every write sends the version that was read; a 409
   `version_conflict` reloads the list. */
import {
  type AutomationSettings, featureStateKeys, retryOnce, scheduledKeys, type ScheduledRunsResponse, type ScheduledTaskBody, type ScheduledTaskOut,
  type ScheduledTaskResponse, type ScheduledTasksResponse, useAuthed, useCore, useMutation, useQuery, useQueryClient,
} from "@crewhub/plugin-sdk/pages";

const enc = encodeURIComponent;

/** `live`: on a page that only shows the list. A form asks once, so nothing changes under what somebody types. */
export function useScheduledTasks(slug: string, live = false) {
  const core = useCore();
  return useQuery({
    queryKey: scheduledKeys.project(slug),
    queryFn: () => core.get<ScheduledTasksResponse>(`/api/projects/${enc(slug)}/scheduled-tasks`),
    enabled: useAuthed() && slug !== "",
    retry: retryOnce,
    refetchInterval: live ? 30_000 : false,
  });
}

export function useScheduledRuns(slug: string, id: string) {
  const core = useCore();
  return useQuery({
    queryKey: scheduledKeys.runs(slug, id),
    queryFn: () => core.get<ScheduledRunsResponse>(`/api/projects/${enc(slug)}/scheduled-tasks/${enc(id)}/runs`),
    enabled: useAuthed() && slug !== "" && id !== "",
    retry: retryOnce,
    refetchInterval: 30_000,
  });
}

function useReload(slug: string) {
  const qc = useQueryClient();
  return () => void qc.invalidateQueries({ queryKey: scheduledKeys.project(slug) });
}

/** The project's switch is a row of the Features table too (CL-849): a write of it refreshes both. */
function useReloadWithFeatureStates(slug: string) {
  const qc = useQueryClient();
  const reload = useReload(slug);
  return () => {
    reload();
    void qc.invalidateQueries({ queryKey: featureStateKeys.project(slug) });
  };
}

/** The project's own On/Off switch for scheduled tasks (compare-and-swap on the settings version; 0 = no row yet). */
export function usePutScheduledSettings(slug: string) {
  const core = useCore();
  const reload = useReloadWithFeatureStates(slug);
  return useMutation({
    mutationFn: (body: { enabled: boolean; version: number }) => core.put<{ settings: AutomationSettings }>(`/api/projects/${enc(slug)}/scheduled-tasks-settings`, body),
    onSettled: reload,
  });
}

export function useCreateScheduledTask(slug: string) {
  const core = useCore();
  const reload = useReload(slug);
  return useMutation({
    mutationFn: (body: ScheduledTaskBody) => core.post<ScheduledTaskResponse>(`/api/projects/${enc(slug)}/scheduled-tasks`, body),
    onSettled: reload,
  });
}

/** A PUT is a full replace carrying the version that was read. */
export function usePutScheduledTask(slug: string) {
  const core = useCore();
  const reload = useReload(slug);
  return useMutation({
    mutationFn: ({ id, body, version }: { id: string; body: ScheduledTaskBody; version: number }) =>
      core.put<ScheduledTaskResponse>(`/api/projects/${enc(slug)}/scheduled-tasks/${enc(id)}`, { ...body, version }),
    onSettled: reload,
  });
}

export function useDeleteScheduledTask(slug: string) {
  const core = useCore();
  const reload = useReload(slug);
  return useMutation({
    mutationFn: ({ id, version }: { id: string; version: number }) => core.del<ScheduledTaskResponse>(`/api/projects/${enc(slug)}/scheduled-tasks/${enc(id)}?version=${version}`),
    onSettled: reload,
  });
}

/* A lead's proposal is opened into a task or declined; a person's session only, with the version that was read (the same one-function form as `api/automations.ts`). */
function useScheduledProposalDecision(slug: string, action: "open" | "decline") {
  const core = useCore();
  const reload = useReload(slug);
  return useMutation({
    mutationFn: ({ id, version }: { id: string; version: number }) => core.post<ScheduledTaskResponse>(`/api/projects/${enc(slug)}/scheduled-tasks/proposals/${enc(id)}/${action}`, { version }),
    onSettled: reload,
  });
}
export const useOpenScheduledProposal = (slug: string) => useScheduledProposalDecision(slug, "open");
export const useDeclineScheduledProposal = (slug: string) => useScheduledProposalDecision(slug, "decline");

/** What a PUT of a saved task carries when only its state changes. */
export const bodyOf = (t: ScheduledTaskOut, state: "draft" | "on" | "off" = t.state === "on" || t.state === "off" ? t.state : "draft"): ScheduledTaskBody => ({
  name: t.name, state, agent: t.agent, instruction: t.instruction, skill: t.skill, schedule: t.schedule, mayProduce: t.mayProduce,
});
