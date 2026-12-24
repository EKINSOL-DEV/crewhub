/* The owner gives a project that an older version made the first version of its roles: a preview, and the step itself, bound to the hash of that preview. */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { projectRoleKeys, rolesReadyKey } from "./keys";
import type { FirstVersionPreviewResponse, FirstVersionRequest, FirstVersionResponse } from "./types";

const path = (slug: string) => `/api/projects/${encodeURIComponent(slug)}/access/first-version`;

export const usePreviewFirstVersion = (slug: string) => useMutation({ mutationFn: () => api.post<FirstVersionPreviewResponse>(`${path(slug)}/preview`, {}) });

export function useGiveFirstVersion(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: FirstVersionRequest) => api.post<FirstVersionResponse>(path(slug), body),
    onSettled: () => Promise.all([projectRoleKeys.project(slug), rolesReadyKey].map((queryKey) => qc.invalidateQueries({ queryKey }))),
  });
}
