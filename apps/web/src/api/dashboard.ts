/* The dashboard's api module: the four small routers the dashboard and the Waiting page read and write (`/api/me/waiting` and `/api/me/activity-seen`, `/api/watchdog`, `/api/activity`,
   `/api/quick-ask`). Keys ["waiting"], ["watchdog"] and ["activity", …] are invalidated by state/events.tsx. */
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, request } from "./client";
import { keys, waitingKeys, activityKeys, healthKeys } from "./keys";
import { projectKeys } from "./projects";
import { useAuthed } from "./session";
import { usePendingRequests } from "./dm";
import { useSession } from "../state/session";
import type { HealthResponse, WatchdogResponse, ActivityFeed, ActivitySeenRequest, ActivitySeenResponse, MeResponse, QuickAskRequest, TicketContextResponse, TicketResponse, WaitingResponse } from "./types";
import { activityQuery, type ActivityFilters } from "../components/dashboard/filters";

/* How many open tickets wait on me (CL-134), and for the owner the requests that wait for a click (CL-958): the badge on "Waiting on you" and on the phone's menu button. Same queries as the page. */
export const useWaitingCount = (): number => {
  const requests = usePendingRequests(useSession().isOwner);
  return (useWaiting().data?.tickets.length ?? 0) + (requests.data?.length ?? 0);
};
export const countLabel = (n: number): string => (n > 99 ? "99+" : String(n));

export const useWaiting = () => useQuery({ queryKey: waitingKeys.all, queryFn: () => api.get<WaitingResponse>("/api/me/waiting"), enabled: useAuthed() });

/* The watchdog's open states and health (admins and agents; a member would get 403, so it is not asked). Key ["watchdog"] is
   invalidated by ticket.stalled / ticket.resumed and polled every 60 s (state/events.tsx). */
export const useWatchdog = (enabled: boolean) =>
  useQuery({ queryKey: healthKeys.watchdog, queryFn: () => api.get<WatchdogResponse>("/api/watchdog"), enabled: useAuthed() && enabled });

/* The write journal, given to a human admin only: `failed` when a fault switched it off. */
export const useWriteJournal = (enabled: boolean) =>
  useQuery({
    queryKey: healthKeys.writeJournal,
    queryFn: async () => (await api.get<HealthResponse>("/api/health")).writeJournal ?? null,
    enabled: useAuthed() && enabled,
    retry: false,
  });

/* The project roles cannot be read, given to a human admin only. Asked again, so the notice goes by itself. */
export const useRolesUnreadable = (enabled: boolean) =>
  useQuery({
    queryKey: healthKeys.rolesUnreadable,
    queryFn: async () => (await api.get<HealthResponse>("/api/health")).rolesUnreadable ?? null,
    enabled: useAuthed() && enabled,
    refetchInterval: 60_000,
    retry: false,
  });

/* The file of the database is gone while crewhub runs (CL-964), given to a human admin only. */
export const useDatabaseFile = (enabled: boolean) =>
  useQuery({
    queryKey: healthKeys.databaseFile,
    queryFn: async () => (await api.get<HealthResponse>("/api/health")).databaseFile ?? null,
    enabled: useAuthed() && enabled,
    refetchInterval: 60_000,
    retry: false,
  });

/* A disk with crewhub's data is almost full (CL-963), given to a human admin only. */
export const useDiskLow = (enabled: boolean) =>
  useQuery({
    queryKey: healthKeys.diskLow,
    queryFn: async () => (await api.get<HealthResponse>("/api/health")).diskLow ?? null,
    enabled: useAuthed() && enabled,
    refetchInterval: 60_000,
    retry: false,
  });

/* The roles are on and these projects have no first version of theirs, given to a human admin only. */
export const useNoFirstVersion = (enabled: boolean) =>
  useQuery({
    queryKey: healthKeys.noFirstVersion,
    queryFn: async () => (await api.get<HealthResponse>("/api/health")).noFirstVersion ?? null,
    enabled: useAuthed() && enabled,
    refetchInterval: 60_000,
    retry: false,
  });

/* Last comment and who has been waiting since when, for the tickets shown: one batched call. */
export function useTicketContext(ids: string[]) {
  const key = [...ids].sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
  return useQuery({
    queryKey: waitingKeys.context(key),
    queryFn: () => api.get<TicketContextResponse>(`/api/activity/context?${key.map((id) => `ticket=${encodeURIComponent(id)}`).join("&")}`),
    enabled: useAuthed() && key.length > 0,
    placeholderData: keepPreviousData,
  });
}

/* Recent activity, newest first, filtered on the server and paged by cursor ("Load more"). */
export function useActivityFeed(filters: ActivityFilters, ready = true) {
  return useInfiniteQuery({
    queryKey: activityKeys.feed(filters),
    queryFn: ({ pageParam }) => api.get<ActivityFeed>(`/api/activity?${activityQuery(filters, pageParam)}`),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.nextCursor,
    enabled: useAuthed() && ready,
    placeholderData: keepPreviousData,
  });
}

export function useQuickAsk() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: QuickAskRequest) => api.post<TicketResponse>("/api/quick-ask", body),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: activityKeys.all });
      void qc.invalidateQueries({ queryKey: projectKeys.all });
    },
  });
}

/* Marks the feed as seen up to `seq` (never automatic); the answer is the stored marker, which only moves forward. */
export function useMarkActivitySeen() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: ActivitySeenRequest) => request<ActivitySeenResponse>("PUT", "/api/me/activity-seen", body),
    onSuccess: ({ seq }) => {
      qc.setQueryData<MeResponse | null>(keys.me, (me) => (me ? { ...me, principal: { ...me.principal, activitySeenSeq: seq } } : me));
    },
  });
}
