/* The Automations pages' requests: their addresses, their keys and what a write refreshes. The server is reached by `useCore()` only. Keys: ["automations", slug] (the list with its settings: one request),
   ["automations", "schema"]. Read: any signed-in person. Write: owner and admins (the server enforces it). Every write sends the version that was read; a 409 `version_conflict` reloads the list. */
import {
  automationKeys, featureStateKeys, retryOnce, useAuthed, useCore, useMutation, useQuery, useQueryClient,
  type AutomationLayoutResponse, type AutomationOut, type AutomationRecoveryResponse, type AutomationResponse, type AutomationSchemaResponse,
  type AutomationSettingsResponse, type AutomationsResponse, type CreateAutomationRequest, type DismissMissedAutomationRequest, type PreviewOut, type ProjectDraftsOut,
  type ProjectRuleDraftsResponse, type ProposalDecisionRequest, type PutAutomationRequest, type PutAutomationSettingsRequest, type ValidateAutomationRequest,
  type ValidateAutomationResponse,
} from "@crewhub/plugin-sdk/pages";

const enc = encodeURIComponent;

/** Where the graph's node positions are read and written. */
export const automationLayoutPath = (slug: string) => `/api/projects/${enc(slug)}/automations/layout`;

export function useAutomationSchema() {
  const core = useCore();
  return useQuery({ queryKey: automationKeys.schema, queryFn: () => core.get<AutomationSchemaResponse>("/api/automations/schema"), enabled: useAuthed(), staleTime: 600_000, retry: false });
}

export function useAutomations(slug: string) {
  const core = useCore();
  return useQuery({
    queryKey: automationKeys.project(slug),
    queryFn: () => core.get<AutomationsResponse>(`/api/projects/${enc(slug)}/automations`),
    enabled: useAuthed() && slug !== "",
    retry: retryOnce,
  });
}

/** CL-487: the draft rules of the project's type and which are installed. Under ["automations", slug], so every reload of the list reloads it too. */
export function useProjectDrafts(slug: string, wanted = true) {
  const core = useCore();
  return useQuery({
    queryKey: automationKeys.drafts(slug),
    queryFn: () => core.get<ProjectRuleDraftsResponse>(`/api/projects/${enc(slug)}/automations/drafts`),
    enabled: useAuthed() && wanted && slug !== "",
    retry: false,
  });
}

function useReload(slug: string) {
  const qc = useQueryClient();
  return () => void qc.invalidateQueries({ queryKey: automationKeys.project(slug) });
}

/** The project's master switch is a row of the Features table too (CL-849): a write of it refreshes both. */
function useReloadWithFeatureStates(slug: string) {
  const qc = useQueryClient();
  const reload = useReload(slug);
  return () => {
    reload();
    void qc.invalidateQueries({ queryKey: featureStateKeys.project(slug) });
  };
}

/** The project's On/Off switch (compare-and-swap on the settings version; 0 = no row yet). */
export function usePutAutomationSettings(slug: string) {
  const core = useCore();
  const reload = useReloadWithFeatureStates(slug);
  return useMutation({
    mutationFn: (body: PutAutomationSettingsRequest) => core.put<AutomationSettingsResponse>(`/api/projects/${enc(slug)}/automations/settings`, body),
    onSettled: reload,
  });
}

/** CL-487: add the type's missing drafts (state draft; the project's switch is never touched). An admin on an active project; the server matches by name, so a second click adds nothing. */
export function useInstallDrafts(slug: string) {
  const core = useCore();
  const reload = useReload(slug);
  return useMutation({
    mutationFn: () => core.post<ProjectDraftsOut>(`/api/projects/${enc(slug)}/automations/drafts/install`, {}),
    onSettled: reload,
  });
}

/** What a PUT of one automation carries (a full replace): its own fields, a new state, and the version that was read. */
export const replaceBody = (a: AutomationOut, state: "on" | "off"): PutAutomationRequest => ({
  name: a.name, when: a.when, filters: a.filters, actions: a.actions, stopAfter: a.stopAfter, state, position: a.position, version: a.version,
});

export function usePutAutomation(slug: string) {
  const core = useCore();
  const reload = useReload(slug);
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: PutAutomationRequest }) => core.put<AutomationResponse>(`/api/projects/${enc(slug)}/automations/${enc(id)}`, body),
    onSettled: reload,
  });
}

export function useDeleteAutomation(slug: string) {
  const core = useCore();
  const reload = useReload(slug);
  return useMutation({
    mutationFn: ({ id, version }: { id: string; version: number }) => core.del<AutomationResponse>(`/api/projects/${enc(slug)}/automations/${enc(id)}?version=${version}`),
    onSettled: reload,
  });
}

/* CL-312 S3: the builder. Validate and preview are read-only POSTs (any signed-in person); create is the person's Save. */
export function useValidateAutomation(slug: string) {
  const core = useCore();
  return useMutation({
    mutationFn: ({ rule, id }: { rule: Record<string, unknown>; id?: string }) =>
      core.post<ValidateAutomationResponse>(`/api/projects/${enc(slug)}/automations/validate`, { automation: rule, ...(id ? { id } : {}) } satisfies ValidateAutomationRequest),
  });
}

export function usePreviewAutomation(slug: string) {
  const core = useCore();
  return useMutation({
    mutationFn: ({ rule, id }: { rule: Record<string, unknown>; id?: string }) =>
      core.post<PreviewOut>(`/api/projects/${enc(slug)}/automations/preview`, { automation: rule, ...(id ? { id } : {}) } satisfies ValidateAutomationRequest),
  });
}

export function useCreateAutomation(slug: string) {
  const core = useCore();
  const reload = useReload(slug);
  return useMutation({
    mutationFn: (body: CreateAutomationRequest) => core.post<AutomationResponse>(`/api/projects/${enc(slug)}/automations`, body),
    onSettled: reload,
  });
}

/* CL-312 S5: a lead's proposal is opened into a draft (then the builder) or declined; a person's session only, with the version that was read. */
function useProposalDecision(slug: string, action: "open" | "decline") {
  const core = useCore();
  const reload = useReload(slug);
  return useMutation({
    mutationFn: ({ id, version }: { id: string; version: number }) =>
      core.post<AutomationResponse>(`/api/projects/${enc(slug)}/automations/proposals/${enc(id)}/${action}`, { version } satisfies ProposalDecisionRequest),
    onSettled: reload,
  });
}
export const useOpenProposal = (slug: string) => useProposalDecision(slug, "open");
export const useDeclineProposal = (slug: string) => useProposalDecision(slug, "decline");

/* CL-496 S2: where the graph's nodes sit. Read by anybody in the project; the PUT is an admin's, with the version that was read (a stale one is a 409 `version_conflict`). */
export const layoutKey = automationKeys.layout;

export function useAutomationLayout(slug: string, wanted = true) {
  const core = useCore();
  return useQuery({
    queryKey: layoutKey(slug),
    queryFn: () => core.get<AutomationLayoutResponse>(automationLayoutPath(slug)),
    enabled: useAuthed() && wanted && slug !== "",
    retry: false,
  });
}

/* CL-860: the events that wait for the automations plugin and the missed ones (an admin's read). */
export function useAutomationRecovery(slug: string) {
  const core = useCore();
  return useQuery({
    queryKey: automationKeys.recovery(slug),
    queryFn: () => core.get<AutomationRecoveryResponse>(`/api/projects/${enc(slug)}/automations/recovery`),
    enabled: useAuthed() && slug !== "",
    retry: retryOnce,
  });
}

export function useDismissMissed(slug: string) {
  const core = useCore();
  const reload = useReload(slug);
  return useMutation({
    mutationFn: ({ sequence, revision }: { sequence: number; revision: number }) =>
      core.post<AutomationRecoveryResponse>(`/api/projects/${enc(slug)}/automations/recovery/${sequence}/dismiss`, { revision } satisfies DismissMissedAutomationRequest),
    onSettled: reload,
  });
}
