/* What a role may do in one project, and what each move of a ticket needs there: the read, the comparison of a change, and the change itself, bound to the hash of
   its comparison. The server decides what a role may contain. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, shouldRetry } from "./client";
import { projectRoleKeys } from "./keys";
import type { RoleContentsPreviewRequest, RoleContentsPreviewResponse, RoleContentsRequest, RoleContentsResponse, RoleContentsSaved } from "./types";

const path = (slug: string) => `/api/projects/${encodeURIComponent(slug)}/access/contents`;

export const useRoleContents = (slug: string) =>
  useQuery({ queryKey: projectRoleKeys.contents(slug), queryFn: () => api.get<RoleContentsResponse>(path(slug)), retry: shouldRetry });

/** A comparison is made from the contents the person looked at (`contentsRevision`); older contents are refused, and read again for the page. */
export function useCompareContents(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (change: RoleContentsPreviewRequest) => api.post<RoleContentsPreviewResponse>(`${path(slug)}/preview`, change),
    onError: () => qc.invalidateQueries({ queryKey: projectRoleKeys.contents(slug) }),
  });
}

export function useSaveContents(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (change: RoleContentsRequest) => api.post<RoleContentsSaved>(path(slug), change),
    onSettled: () => qc.invalidateQueries({ queryKey: projectRoleKeys.project(slug) }), /* the contents are under it */
  });
}
