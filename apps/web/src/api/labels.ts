/* The labels routers' api module (`/api/projects/{slug}/labels`, `/api/labels?scope=global`): the Labels card of Settings → Projects, and the picker lists of the board filters.
   The key ["labels", slug] is the project's list (its labels plus the global ones; an admin's carries `usage`), ONE hook for the card, the pickers and the ticket page (CL-619), so a save
   refreshes them all; the global list has its own key under ["labels"]. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError } from "./client";
import { labelKeys } from "./keys";
import { isConflict } from "./errors";
import { useAuthed } from "./session";
import type { CreateLabelRequest, LabelResponse, LabelsResponse, PatchLabelRequest } from "./types";

const enc = encodeURIComponent;

export const projectLabelsPath = (slug: string) => `/api/projects/${enc(slug)}/labels`;
export const globalLabelsPath = "/api/labels?scope=global";

const labelsKey = (slug: string | null) => (slug === null ? labelKeys.global : labelKeys.project(slug));

/** A project's labels. The Labels card reads them with the default freshness; the board's filter pickers (the filter bar, its phone sheet, the automations graph) and the ticket page pass `staleTime: 60_000`. */
export function useProjectLabels(slug: string, staleTime?: number) {
  return useQuery({
    queryKey: labelsKey(slug),
    queryFn: () => api.get<LabelsResponse>(projectLabelsPath(slug)),
    ...(staleTime === undefined ? {} : { staleTime }),
    enabled: useAuthed() && slug !== "",
  });
}

export function useGlobalLabels() {
  return useQuery({
    queryKey: labelsKey(null),
    queryFn: () => api.get<LabelsResponse>(globalLabelsPath),
    enabled: useAuthed(),
  });
}

/** Create, rename, recolour and delete the project's own labels. A lost compare-and-swap reloads the list. */
export function useLabelMutations(slug: string) {
  const qc = useQueryClient();
  const refresh = () => void qc.invalidateQueries({ queryKey: labelKeys.all });
  const onError = (e: unknown) => {
    if (isConflict(e)) refresh();
  };
  const create = useMutation({
    mutationFn: (body: CreateLabelRequest) => api.post<LabelResponse>(projectLabelsPath(slug), body),
    onSuccess: refresh,
  });
  const patch = useMutation({
    mutationFn: ({ id, ...body }: PatchLabelRequest & { id: string }) => api.patch<LabelResponse>(`${projectLabelsPath(slug)}/${enc(id)}`, body),
    onSuccess: refresh,
    onError,
  });
  const remove = useMutation({
    mutationFn: ({ id, revision }: { id: string; revision: number }) => api.del(`${projectLabelsPath(slug)}/${enc(id)}?revision=${revision}`),
    onSuccess: refresh,
    onError: (e) => {
      if (isConflict(e) || (e instanceof ApiError && e.code === "label_in_use")) refresh();
    },
  });
  return { create, patch, remove };
}
