/* The owner gives every project the first version of its roles, all at once and one time, bound to the comparison that was read (POST /api/permissions/preview). */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { projectRoleKeys, rolesReadyKey } from "./keys";
import type { FirstFillingRequest, FirstFillingResponse } from "./types";

export function useFillRoles() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: FirstFillingRequest) => api.post<FirstFillingResponse>("/api/access/first-filling", body),
    onSettled: () => Promise.all([projectRoleKeys.all, rolesReadyKey].map((queryKey) => qc.invalidateQueries({ queryKey }))),
  });
}
