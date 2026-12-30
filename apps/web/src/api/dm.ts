/* The dm, bubbles and delegations routers' api module (the chat dock, CL-179/232/240/281): keys, paths and the hooks that only read or write the server. Keys: ["global-feature", "bubbles"] (the Chat flag, api/features.ts), ["bubbles-pins"],
   ["dm-threads"], ["dm-messages", agent], ["delegations", "pending"]. The chat itself (its draft, its staged files, the message field) is `useChat` in components/bubbles/queries.ts. */
import { useEffect } from "react";
import { useInfiniteQuery, useMutation, useMutationState, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, shouldRetry } from "./client";
import { agentKeys, dmKeys } from "./keys";
import { globalFeatureQuery } from "./features";
import { isLiveLead, type AgentRole, type AgentsDetailResponse, type BubblesResponse, type DmMessageRequest, type DmMessageResponse, type DmMessagesResponse, type DmThreadsResponse, type PendingRequestsResponse } from "./types";

/** The chat with one agent: `/messages`, `/read` hang under it. */
export const dmThreadPath = (agent: string) => `/api/dm/threads/${encodeURIComponent(agent)}`;

export { dmKeys };

/** The Chat flag: the one entry of `GET /api/features/global/bubbles` (the Settings switch reads the same), as a boolean (an older installation without the setting reads as off), polled every 30 s. */
export function useBubblesFeature(enabled: boolean) {
  return useQuery({ ...globalFeatureQuery("bubbles"), select: (feature) => feature?.value === true, enabled, refetchInterval: 30_000 });
}

/** CL-674: the Chat can open an agent only for an admin, with the Chat feature on, and when that agent is an enabled lead of the dock's list. `liveLeadOf` finds it in the list (a plain `===` on the id, as every caller had it: a caller that must refuse a missing id says so itself; a null or missing entry of the list is skipped), `chatCanOpen` is the whole answer: every screen that shows a "message this lead" control asks these two, not its own copy. */
export function liveLeadOf<T extends { id: string; role: AgentRole; disabled: boolean }>(agents: readonly T[] | undefined, id: string | undefined): T | undefined {
  return agents?.find((a) => a != null && a.id === id && isLiveLead(a)); // `a != null`: a hole of a sparse array or a null entry is skipped, not read (the API never sends one)
}
export const chatCanOpen = (isAdmin: boolean, feature: boolean | undefined, lead: unknown): boolean => isAdmin && feature === true && !!lead;

export function useBubblesData() {
  const qc = useQueryClient();
  useEffect(() => {
    const reconcile = () => { if (!document.hidden) void qc.invalidateQueries({ queryKey: dmKeys.threads }); };
    const interval = setInterval(reconcile, 60_000);
    window.addEventListener("focus", reconcile);
    document.addEventListener("visibilitychange", reconcile);
    return () => { clearInterval(interval); window.removeEventListener("focus", reconcile); document.removeEventListener("visibilitychange", reconcile); };
  }, [qc]);
  const pins = useQuery({ queryKey: dmKeys.pins, queryFn: () => api.get<BubblesResponse>("/api/me/bubbles"), retry: shouldRetry });
  const threads = useQuery({ queryKey: dmKeys.threads, queryFn: () => api.get<DmThreadsResponse>("/api/dm/threads"), retry: shouldRetry });
  const agents = useQuery({ queryKey: agentKeys.all, queryFn: () => api.get<AgentsDetailResponse>("/api/agents"), retry: shouldRetry });
  return { pins, threads, agents };
}

/* CL-240: the owner's bound requests that wait for a click. Polled (a lead asks while the page is open). CL-351: a refusal is NOT an empty list: a 403 `owner_only` (an admin who is not the
   owner) and a 409 `owner_unavailable` (no enabled admin owner, with its reason) are errors of this query, and the chat and the lead hand-off say them in one plain sentence (`PendingRefusal`). */
export const pendingKey = ["delegations", "pending"] as const;

const requestsQuery = { queryKey: pendingKey, retry: shouldRetry, refetchInterval: 15_000,
  queryFn: () => api.get<PendingRequestsResponse>("/api/delegations/pending") };

export function usePendingRequests(enabled: boolean) {
  return useQuery({ ...requestsQuery, enabled, select: (all) => all.requests });
}

/** CL-949: what the owner confirmed and nobody used yet; from the same answer. */
export function useConfirmedRequests(enabled = true) {
  return useQuery({ ...requestsQuery, enabled, select: (all) => all.confirmed ?? [] });
}

export type WithdrawOutcome = "withdrawn" | "used" | "expired";
export function useWithdrawRequest() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.post<{ outcome: WithdrawOutcome }>(`/api/delegations/${encodeURIComponent(id)}/withdraw`),
    onSettled: () => void qc.invalidateQueries({ queryKey: pendingKey }),
  });
}

/** The sentence key (and the reason words) for a refused pending list; null for any other error. */
export function pendingRefusal(error: unknown): { key: string; reason: string } | null {
  if (!(error instanceof ApiError)) return null;
  if (error.status === 403 && error.code === "owner_only") return { key: "agents.request.refused.owner_only", reason: "" };
  if (error.status === 409 && error.code === "owner_unavailable") {
    const raw = (error.detail as { reason?: unknown } | null)?.reason;
    const reason = raw === "owner_missing" || raw === "owner_not_admin" || raw === "owner_disabled" ? raw : "owner_unknown";
    return { key: "agents.request.refused.owner_unavailable", reason: `agents.request.refused.${reason}` };
  }
  return null;
}

/** CL-352: the `owner_only` sentence is about who may CONFIRM requests, so it stands only where requests are asked: the chat with the agent that holds the crewhub lead role (and the lead hand-off), not
    in every chat. The `owner_unavailable` sentence (the owner cannot confirm at all) stays in every chat. */
export function refusalShownInChat(error: unknown, agentIsCrewhubLead: boolean): boolean {
  const refusal = pendingRefusal(error);
  return refusal !== null && (agentIsCrewhubLead || refusal.key !== "agents.request.refused.owner_only");
}

const decideKey = ["delegations", "decide"] as const;

/** The requests (by id) whose Confirm or Decline is on its way, from ANY card: the thread's card and the one pinned above the message field show the same busy state. */
export function useDecidingRequests(): string[] {
  return useMutationState({ filters: { mutationKey: decideKey, status: "pending" }, select: (m) => (m.state.variables as { id: string } | undefined)?.id ?? "" });
}

export function useDecideRequest() {
  const qc = useQueryClient();
  return useMutation({
    mutationKey: decideKey,
    mutationFn: ({ id, decision }: { id: string; decision: "confirm" | "decline" }) => api.post(`/api/delegations/${encodeURIComponent(id)}/${decision}`),
    onSettled: () => void qc.invalidateQueries({ queryKey: pendingKey }),
  });
}

export function usePins() {
  const qc = useQueryClient();
  return useMutation({ scope: { id: "bubbles-pins" },
    mutationFn: ({ agentId, pinned }: { agentId: string; pinned: boolean }) => {
      const allowed = new Set(qc.getQueryData<AgentsDetailResponse>(agentKeys.all)?.agents.filter((a) => isLiveLead(a)).map((a) => a.id));
      const current = (qc.getQueryData<BubblesResponse>(dmKeys.pins)?.pinnedAgentIds ?? []).filter((id) => allowed.has(id));
      const pinnedAgentIds = pinned ? [...new Set([...current, agentId])] : current.filter((id) => id !== agentId);
      return api.put<BubblesResponse>("/api/me/bubbles", { pinnedAgentIds });
    },
    onSuccess: (data) => qc.setQueryData(dmKeys.pins, data),
  });
}

/* CL-291: a page can SEND a line to an agent as the owner's own chat message: the same POST the message field makes (`useChat`'s send), no route of its own. The chat's
   lists are refreshed, so the message shows in the chat as any other. The answer is the message the server returns (its id is what a bound request names). */
export function useSendLine(agent: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (bodyMarkdown: string) => api.post<DmMessageResponse>(`${dmThreadPath(agent)}/messages`, { bodyMarkdown, clientId: crypto.randomUUID() } satisfies DmMessageRequest),
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: dmKeys.messages(agent) });
      await qc.invalidateQueries({ queryKey: dmKeys.threads });
    },
  });
}

/** The messages of a chat (the chat's own cache entry), read newest-first page by page; `every` re-reads them (ms), `false` only on demand. */
export function useDmMessages(agent: string, enabled: boolean, every: number | false) {
  const path = dmThreadPath(agent);
  return useInfiniteQuery({ queryKey: dmKeys.messages(agent), initialPageParam: null as string | null, enabled, refetchInterval: every, retry: shouldRetry,
    queryFn: ({ pageParam }) => api.get<DmMessagesResponse>(`${path}/messages${pageParam ? `?before=${encodeURIComponent(pageParam)}` : ""}`),
    getNextPageParam: (page) => page.nextCursor });
}
