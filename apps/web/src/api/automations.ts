/* The automations router's api module (the project's Automations tab, CL-312 S1b): its paths, its keys and what its writes refresh. Keys: ["automations", slug] (the list with its settings: one request), ["automations", "schema"].
   Read: any signed-in person. Write: owner and admins (the server enforces it). Every write sends the version that was read; a 409 `version_conflict` reloads the list. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, retryOnce } from "./client";
import { useAgentsDetailList } from "./agents";
import { automationKeys, featureStateKeys } from "./keys";
import { useAuthed } from "./session";
import type {
  AutomationLayoutResponse, AutomationOut, AutomationResponse, AutomationSchemaResponse, AutomationSettingsResponse, AutomationsResponse, CreateAutomationRequest, PreviewOut, PutAutomationRequest,
  ProjectDraftsOut, ProjectRuleDraftsResponse, TypeDraftsResponse, ProposalDecisionRequest, PutAutomationLayoutRequest, PutAutomationSettingsRequest, ValidateAutomationRequest, ValidateAutomationResponse,
} from "./types";

const enc = encodeURIComponent;

/** Where the graph's node positions are read and written. */
export const automationLayoutPath = (slug: string) => `/api/projects/${enc(slug)}/automations/layout`;

export function useAutomationSchema() {
  return useQuery({ queryKey: automationKeys.schema, queryFn: () => api.get<AutomationSchemaResponse>("/api/automations/schema"), enabled: useAuthed(), staleTime: 600_000, retry: false });
}

export function useAutomations(slug: string) {
  return useQuery({
    queryKey: automationKeys.project(slug),
    queryFn: () => api.get<AutomationsResponse>(`/api/projects/${enc(slug)}/automations`),
    enabled: useAuthed() && slug !== "",
    retry: retryOnce,
  });
}

/** CL-487: the draft rules of the project's type and which are installed. Under ["automations", slug], so every reload of the list reloads it too. */
export function useProjectDrafts(slug: string, wanted = true) {
  return useQuery({
    queryKey: automationKeys.drafts(slug),
    queryFn: () => api.get<ProjectRuleDraftsResponse>(`/api/projects/${enc(slug)}/automations/drafts`),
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
  const reload = useReloadWithFeatureStates(slug);
  return useMutation({
    mutationFn: (body: PutAutomationSettingsRequest) => api.put<AutomationSettingsResponse>(`/api/projects/${enc(slug)}/automations/settings`, body),
    onSettled: reload,
  });
}

/** CL-487: add the type's missing drafts (state draft; the project's switch is never touched). An admin on an active project; the server matches by name, so a second click adds nothing. */
export function useInstallDrafts(slug: string) {
  const reload = useReload(slug);
  return useMutation({
    mutationFn: () => api.post<ProjectDraftsOut>(`/api/projects/${enc(slug)}/automations/drafts/install`, {}),
    onSettled: reload,
  });
}

/** What a PUT of one automation carries (a full replace): its own fields, a new state, and the version that was read. */
export const replaceBody = (a: AutomationOut, state: "on" | "off"): PutAutomationRequest => ({
  name: a.name, when: a.when, filters: a.filters, actions: a.actions, stopAfter: a.stopAfter, state, position: a.position, version: a.version,
});

export function usePutAutomation(slug: string) {
  const reload = useReload(slug);
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: PutAutomationRequest }) => api.put<AutomationResponse>(`/api/projects/${enc(slug)}/automations/${enc(id)}`, body),
    onSettled: reload,
  });
}

export function useDeleteAutomation(slug: string) {
  const reload = useReload(slug);
  return useMutation({
    mutationFn: ({ id, version }: { id: string; version: number }) => api.del<AutomationResponse>(`/api/projects/${enc(slug)}/automations/${enc(id)}?version=${version}`),
    onSettled: reload,
  });
}

/* CL-312 S3: the builder. Validate and preview are read-only POSTs (any signed-in person); create is the person's Save. */
export function useValidateAutomation(slug: string) {
  return useMutation({
    mutationFn: ({ rule, id }: { rule: Record<string, unknown>; id?: string }) =>
      api.post<ValidateAutomationResponse>(`/api/projects/${enc(slug)}/automations/validate`, { automation: rule, ...(id ? { id } : {}) } satisfies ValidateAutomationRequest),
  });
}

export function usePreviewAutomation(slug: string) {
  return useMutation({
    mutationFn: ({ rule, id }: { rule: Record<string, unknown>; id?: string }) =>
      api.post<PreviewOut>(`/api/projects/${enc(slug)}/automations/preview`, { automation: rule, ...(id ? { id } : {}) } satisfies ValidateAutomationRequest),
  });
}

export function useCreateAutomation(slug: string) {
  const reload = useReload(slug);
  return useMutation({
    mutationFn: (body: CreateAutomationRequest) => api.post<AutomationResponse>(`/api/projects/${enc(slug)}/automations`, body),
    onSettled: reload,
  });
}

/* CL-312 S5: a lead's proposal is opened into a draft (then the builder) or declined; a person's session only, with the version that was read. */
function useProposalDecision(slug: string, action: "open" | "decline") {
  const reload = useReload(slug);
  return useMutation({
    mutationFn: ({ id, version }: { id: string; version: number }) =>
      api.post<AutomationResponse>(`/api/projects/${enc(slug)}/automations/proposals/${enc(id)}/${action}`, { version } satisfies ProposalDecisionRequest),
    onSettled: reload,
  });
}
export const useOpenProposal = (slug: string) => useProposalDecision(slug, "open");
export const useDeclineProposal = (slug: string) => useProposalDecision(slug, "decline");

/* A lead's display name by id (the agents list is admin only; anybody else sees the id). */
export function useAgentNames(enabled: boolean): (id: string) => string {
  const q = useAgentsDetailList(enabled);
  return (id) => q.data?.agents.find((a) => a.id === id)?.displayName || id;
}

/* CL-496 S2: where the graph's nodes sit. Read by anybody in the project; the PUT is an admin's, with the version that was read (a stale one is a 409 `version_conflict`). */
export const layoutKey = automationKeys.layout;

export function useAutomationLayout(slug: string, wanted = true) {
  return useQuery({
    queryKey: layoutKey(slug),
    queryFn: () => api.get<AutomationLayoutResponse>(automationLayoutPath(slug)),
    enabled: useAuthed() && wanted && slug !== "",
    retry: false,
  });
}

export const putAutomationLayout = (slug: string, body: PutAutomationLayoutRequest) => api.put<AutomationLayoutResponse>(automationLayoutPath(slug), body);

/** CL-437: the draft rules of a project type (names and why), for the wizard's "use the <type> rule template?"; none for no type. A type without drafts answers an empty list: no question. */
export function useTypeDrafts(type: string) {
  const found = useQuery({ queryKey: automationKeys.typeDrafts(type), queryFn: () => api.get<TypeDraftsResponse>(`/api/automations/drafts?type=${enc(type)}`), enabled: useAuthed() && type !== "", staleTime: 600_000, retry: false });
  return found.data?.drafts ?? NO_DRAFTS;
}
const NO_DRAFTS: TypeDraftsResponse["drafts"] = [];
