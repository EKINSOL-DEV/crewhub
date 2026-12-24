/* The agents router's paths (`/api/agents`, `/api/agent-rights`): every page that reads or changes an agent names the route through these, so a route
   rename on the server is one edit. The hooks of the agents list, the inventory and the agent controls follow the paths. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo } from "react";
import { api, shouldRetry } from "./client";
import { dmKeys } from "./dm";
import { keys, agentKeys } from "./keys";
import { useAuthed } from "./session";
import { isLiveLead } from "./types";
import type { AgentPatchedResponse,
  PrincipalKind, AgentProfilesResponse, AgentSummaryResponse, AgentsDetailResponse, GrantRightRequest, LaneAccountRequest, LaneModelRequest, LanePermissionModeRequest, PatchAgentRequest, ExternalLimitsRequest,
  ProfileModelRequest, ReaderReadsResponse, RoleFlagRequest,
} from "./types";

const enc = encodeURIComponent;

export const agentsPath = "/api/agents";
export const agentPath = (id: string) => `/api/agents/${enc(id)}`;
export const agentProjectPath = (id: string, slug: string) => `/api/agents/${enc(id)}/projects/${enc(slug)}`;
export const agentKeysPath = (id: string) => `/api/agents/${enc(id)}/keys`;
export const agentKeyRevokePath = (id: string, fingerprint: string) => `/api/agents/${enc(id)}/keys/${enc(fingerprint)}/revoke`;
export const agentLanePath = (id: string, part: "account" | "model" | "permission-mode") => `/api/agents/${enc(id)}/lane/${part}`;
export const agentOperatorPath = (id: string) => `/api/agents/${enc(id)}/operator`;
export const agentProtectedPath = (id: string) => `/api/agents/${enc(id)}/protected`;
export const agentExternalLimitsPath = (id: string) => `/api/agents/${enc(id)}/external-limits`;
export const agentReadsPath = (id: string) => `/api/agents/${enc(id)}/reads`;
export const agentStartRequestPath = (id: string) => `/api/agents/${enc(id)}/start-request`;
export const agentTerminalPath = (id: string) => `/api/agents/${enc(id)}/terminal`;
export const agentSummaryPath = (id: string) => `/api/agents/${enc(id)}/summary`;
export const agentRightsPath = "/api/agent-rights";
export const agentProfilesPath = "/api/agent-profiles";
export const agentProfileModelPath = (id: string) => `/api/agent-profiles/${enc(id)}/model`;
export const agentRightRevokePath = (id: string) => `/api/agent-rights/${enc(id)}/revoke`;

export function useAgents(enabled = true) {
  return useQuery({ queryKey: keys.agents, queryFn: () => api.get<AgentsDetailResponse>("/api/agents"), enabled });
}

/** One agent's summary (the tickets it works on): the same entry the chat reads (`["dm-summary", name]`), asked only when `wanted`; a refusal is not retried. */
export function useAgentSummary(name: string, wanted: boolean) {
  return useQuery({ queryKey: dmKeys.summary(name), queryFn: () => api.get<AgentSummaryResponse>(agentSummaryPath(name)), enabled: wanted, retry: false });
}

/** The agents with their lanes and last-seen times, read every 15 s once signed in (the lead step of the setup reads them). Same entry as `useAgents`: while this page is mounted every reader of it is refreshed every 15 s. */
export function useAgentsDetailPolled() {
  return useQuery({
    queryKey: agentKeys.all,
    queryFn: () => api.get<AgentsDetailResponse>(agentsPath),
    enabled: useAuthed(),
    retry: shouldRetry,
    refetchInterval: 15_000,
  });
}

/* One entry for `GET /api/agents` (CL-619): the hooks below keep their own options (`enabled`, `staleTime`, `retry`, the poll), the key is shared, so a page that mounts two of them sends one request and an invalidation of ["agents"] reaches every one. */

/** The valid leads of the automation builder and of the scheduled task form (admin only; the server validates again): the same entry as the others, kept a minute. */
export function useAgentsDetailList(enabled: boolean) {
  return useQuery({ queryKey: agentKeys.all, queryFn: () => api.get<AgentsDetailResponse>(agentsPath), enabled: useAuthed() && enabled, staleTime: 60_000, retry: false });
}

/** The project's valid leads (enabled, not external, a lead of it or a member): what an automation or a scheduled task may run on, ask or send to. Admin only; the server validates again. */
export function useProjectLeads(slug: string, enabled: boolean): { id: string; label: string }[] {
  const q = useAgentsDetailList(enabled);
  return useMemo(
    () => (q.data?.agents ?? []).filter((a) => isLiveLead(a) && !a.external && [...a.projects.lead, ...a.projects.member].some((p) => p.slug === slug)).map((a) => ({ id: a.id, label: a.displayName || a.id })),
    [q.data, slug],
  );
}

/** "Ask your assistant" in the automation builder and "Ask the lead" on a scheduled task: is the agent a lead in the chat dock? For an admin. */
export function useDockAgents(enabled: boolean) {
  return useQuery({ queryKey: agentKeys.all, queryFn: () => api.get<AgentsDetailResponse>(agentsPath), retry: shouldRetry, enabled });
}

/** The inventory of Settings → Agents: the agents with their lanes and the Claude accounts (read only: CL-233). */
export async function readAgentsInventory() {
  const [agents, lanes, accounts] = await Promise.all([
    api.get<import("./types").AgentsDetailResponse>("/api/agents"),
    api.get<import("./types").LanesResponse>("/api/lanes"),
    api.get<import("./types").ClaudeAccountsResponse>("/api/claude-accounts"),
  ]);
  return { mode: "inventory" as const, fetchedAt: Date.now(), ...agents, ...lanes, ...accounts };
}

export function useAgentsInventory(enabled = true) {
  return useQuery({ queryKey: agentKeys.inventory, queryFn: readAgentsInventory, enabled, retry: shouldRetry, refetchInterval: 30_000 });
}

/** CL-605: the role profiles (MODELS.md's roles table), in the export's order (the server sorts them). A human admin reads them (the crewhub lead's key too, not from here). */
export function useAgentProfiles(enabled = true) {
  return useQuery({ queryKey: agentKeys.profiles, queryFn: () => api.get<AgentProfilesResponse>(agentProfilesPath), enabled, retry: shouldRetry });
}

/* CL-667: the writes of the agents screens (keys, rights, memberships, the operator flag, the lane's account, model and permission mode, disable), ONE typed function each: its method
   and path are fixed here and its body is the generated request type. A function returns an `AgentWrite` that only `useAgentWrite` can send, so a screen cannot choose a method,
   a path or a body itself. Each request is what the screen sent before, byte for byte: `api.post` without a body sends `{}`; the membership PUT has no body type (the route reads
   none), and its two screens keep what they sent (the projects dialog no body, the members card `{}`). */
export interface AgentWrite<T = unknown> { readonly what: string; readonly answers?: T }
const sends = new WeakMap<AgentWrite, () => Promise<unknown>>();
function agentWrite<T>(what: string, send: () => Promise<T>): AgentWrite<T> {
  const write: AgentWrite<T> = { what };
  sends.set(write, send);
  return write;
}

export const addAgentToProjectWrite = (id: string, slug: string, body?: Record<string, never>) => agentWrite("membership.add", () => api.put<unknown>(agentProjectPath(id, slug), body));
export const removeAgentFromProjectWrite = (id: string, slug: string) => agentWrite("membership.remove", () => api.del<unknown>(agentProjectPath(id, slug)));
export const patchAgentWrite = (id: string, body: PatchAgentRequest) => agentWrite("agent.patch", () => api.patch<AgentPatchedResponse>(agentPath(id), body));
export const setAgentOperatorWrite = (id: string, body: RoleFlagRequest) => agentWrite("agent.operator", () => api.put<unknown>(agentOperatorPath(id), body));
export const setAgentProtectedWrite = (id: string, body: RoleFlagRequest) => agentWrite("agent.protected", () => api.put<unknown>(agentProtectedPath(id), body));
export const setExternalLimitsWrite = (id: string, body: ExternalLimitsRequest) => agentWrite("agent.externalLimits", () => api.put<unknown>(agentExternalLimitsPath(id), body));
export const revokeAgentKeyWrite = (id: string, fingerprint: string) => agentWrite("key.revoke", () => api.post<unknown>(agentKeyRevokePath(id, fingerprint)));
export const grantAgentRightWrite = (body: GrantRightRequest) => agentWrite("right.grant", () => api.post<unknown>(agentRightsPath, body));
export const revokeAgentRightWrite = (rightId: string) => agentWrite("right.revoke", () => api.post<unknown>(agentRightRevokePath(rightId)));
export const setLaneAccountWrite = (id: string, body: LaneAccountRequest) => agentWrite("lane.account", () => api.put<unknown>(agentLanePath(id, "account"), body));
export const setLaneModelWrite = (id: string, body: LaneModelRequest) => agentWrite("lane.model", () => api.put<unknown>(agentLanePath(id, "model"), body));
export const setLanePermissionModeWrite = (id: string, body: LanePermissionModeRequest) => agentWrite("lane.permission", () => api.put<unknown>(agentLanePath(id, "permission-mode"), body));
export const setProfileModelWrite = (id: string, body: ProfileModelRequest) => agentWrite("profile.model", () => api.put<unknown>(agentProfileModelPath(id), body));

/** The one mutation of a screen's agent writes (as `useAgentControl` was: its pending and error state are shared by that screen's writes), and after each the inventory, the
   change lines and the role profiles (CL-605) are read again. It sends only an `AgentWrite` made above. */
export function useAgentWrite<T = unknown>() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (write: AgentWrite<T>) => {
      const send = sends.get(write);
      if (send === undefined) throw new Error("not an agent write of api/agents.ts");
      return send() as Promise<T>;
    },
    onSettled: () => { void qc.invalidateQueries({ queryKey: agentKeys.inventory }); void qc.invalidateQueries({ queryKey: agentKeys.changesAll }); void qc.invalidateQueries({ queryKey: agentKeys.profiles }); },
  });
}

/** CL-337: one change of an agent's project memberships or coordinator / operator flags, as the audit trail says it (who, when, what; nothing else). */
export interface AgentChange { id: number; at: string; actorId: string; actorName: string; actorKind: PrincipalKind; actorNow: string | null; action: string; outcome: string; project: string | null }

/** The last change(s) of ONE agent (a human admin reads them; newest first). */
export function useAgentChanges(agentId: string, limit = 1) {
  return useQuery({
    queryKey: agentKeys.changes(agentId, limit),
    queryFn: async () => (await api.get<{ changes: AgentChange[] }>(`/api/agents/${encodeURIComponent(agentId)}/changes?limit=${limit}`)).changes,
    retry: shouldRetry,
  });
}

/** The read log of a read-only bot (CL-313): its latest requests, polled every 30 s. Owner and admin only (the route is). */
export function useReaderReads(agentId: string) {
  return useQuery({
    queryKey: agentKeys.readerReads(agentId),
    queryFn: () => api.get<ReaderReadsResponse>(`${agentReadsPath(agentId)}?limit=50`),
    retry: shouldRetry,
    refetchInterval: 30_000,
  });
}

/* The three requests the external-bot dialogs chain (a bot is made, put on its projects, given a key). They are plain requests, not mutations: the dialogs keep their own steps and
   retries (a step that is done is not done twice), and a key's digest must not sit in the MutationCache. They return nothing: the answer of a key request is not for any screen. */
export async function createAgent(body: Record<string, unknown>): Promise<void> {
  await api.post(agentsPath, body);
}

export async function addAgentToProject(id: string, slug: string): Promise<void> {
  await api.put(agentProjectPath(id, slug), {});
}

export async function addAgentKey(id: string, digest: string, expectViewer: boolean): Promise<void> {
  await api.post(agentKeysPath(id), { digest, expectViewer });
}
