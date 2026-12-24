/* Giving and taking a project role: the read (with the history in it), the preview of one change, and the change itself, bound to the hash of its preview.
   The server decides who may hold what. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, shouldRetry } from "./client";
import { projectRoleKeys } from "./keys";
import type { ProjectRolesResponse, RoleChangePreviewRequest, RoleChangePreviewResponse, RoleChangeRequest } from "./types";

export interface RoleChange extends RoleChangePreviewRequest { principalId: string }

const root = (slug: string) => `/api/projects/${encodeURIComponent(slug)}/access`;
const path = (slug: string, change: RoleChange) => `${root(slug)}/${encodeURIComponent(change.principalId)}/roles`;

export const useProjectRoles = (slug: string) =>
  useQuery({ queryKey: projectRoleKeys.project(slug), queryFn: () => api.get<ProjectRolesResponse>(`${root(slug)}/roles`), retry: shouldRetry });

export const usePreviewRole = (slug: string) =>
  useMutation({ mutationFn: (change: RoleChange) => api.post<RoleChangePreviewResponse>(`${path(slug, change)}/preview`, { change: change.change, role: change.role } satisfies RoleChangePreviewRequest) });

export function useChangeRole(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ hash, ...change }: RoleChange & { hash: string }) => api.post<unknown>(path(slug, change), { change: change.change, role: change.role, hash } satisfies RoleChangeRequest),
    onSettled: () => qc.invalidateQueries({ queryKey: projectRoleKeys.project(slug) }),
  });
}
