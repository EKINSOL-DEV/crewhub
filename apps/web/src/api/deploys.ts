/* The deploys router's api module (CL-128): Ready for deploy and Deploy. Keys: ["deploys", slug] (the latest request of a project); a `deploy.updated`
   event refreshes ["deploys"] (state/events.tsx), and while a request is open the panel also polls every 15 s. */
import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { ticketListKeys, boardKeys, deployKeys } from "./keys";
import { projectKeys, useProjectFeature } from "./projects";
import { useAuthed } from "./session";
import { OPEN_DEPLOY_STATES, type Deploy, type DeployList, type DeployNext, type DeployResponse, type PressRequest } from "./types";

const enc = encodeURIComponent;
export const DEPLOY_POLL_MS = 15_000;

export const useDeployFeature = (slug: string) => useProjectFeature(slug, "deploy");
export const isOpen = (d: Deploy | null | undefined): boolean => d != null && OPEN_DEPLOY_STATES.includes(d.state);

/* The project's latest deploy request, or null. Polls while it is open (the event stream does the rest). */
export function useLatestDeploy(slug: string, enabled: boolean) {
  return useQuery({
    queryKey: deployKeys.project(slug),
    queryFn: async () => (await api.get<DeployList>(`/api/deploys?project=${enc(slug)}&limit=1`)).deploys[0] ?? null,
    enabled: useAuthed() && enabled && slug !== "",
    refetchInterval: (q) => (isOpen(q.state.data) ? DEPLOY_POLL_MS : false),
  });
}

function invalidate(qc: QueryClient, slug: string) {
  for (const key of [deployKeys.project(slug), boardKeys.project(slug), ticketListKeys.all, projectKeys.all]) void qc.invalidateQueries({ queryKey: key });
}

/* CL-947: the repository, the branch and its newest commit, read once each time the window opens (and by `refetch`), never by itself. */
export function useNextDeploy(slug: string) {
  return useQuery({
    queryKey: deployKeys.next(slug),
    queryFn: () => api.get<DeployNext>(`/api/projects/${enc(slug)}/deploys/next`),
    retry: false,
    staleTime: Infinity,
    gcTime: 0,
  });
}

/* The press sends what the owner saw; the server refuses anything else (409 `head_moved`, `target_changed`, `tickets_changed`). */
export function usePressDeploy(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (seen: PressRequest) => api.post<DeployResponse>(`/api/projects/${enc(slug)}/deploys`, seen),
    onSuccess: ({ deploy }) => qc.setQueryData(deployKeys.project(slug), deploy),
    onSettled: () => invalidate(qc, slug),
  });
}

export function useCancelDeploy(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (d: Deploy) => api.post<DeployResponse>(`/api/deploys/${enc(d.id)}/cancel`, { revision: d.revision }),
    onSuccess: ({ deploy }) => qc.setQueryData(deployKeys.project(slug), deploy),
    onSettled: () => invalidate(qc, slug),
  });
}

/* The owner frees the slot of an operator that went silent past its lease (409 `lease_alive` before): the typed sentence names the risk. */
export const FORCE_PHRASE = "the deploy may still be running";
export const leaseExpired = (d: Deploy, now: number = Date.now()): boolean =>
  (d.state === "running" || d.state === "cancelling") && d.leaseExpiresAt !== null && Date.parse(d.leaseExpiresAt) <= now;
export const phraseOk = (typed: string): boolean => typed.toLowerCase().split(/\s+/).filter(Boolean).join(" ") === FORCE_PHRASE;

export function useForceRelease(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { deploy: Deploy; confirm: string }) =>
      api.post<DeployResponse>(`/api/deploys/${enc(v.deploy.id)}/force-release`, { revision: v.deploy.revision, confirm: v.confirm }),
    onSuccess: ({ deploy }) => qc.setQueryData(deployKeys.project(slug), deploy),
    onSettled: () => invalidate(qc, slug),
  });
}
