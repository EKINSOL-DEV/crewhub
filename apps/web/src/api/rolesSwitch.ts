/* The switch of the project roles (CL-853): where it stands, and the owner's way out. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { featureKeys, projectRoleKeys, rolesSwitchKey } from "./keys";

/** `null`: crewhub cannot read it. That is not off. */
export type RolesPosition = "off" | "log" | "on" | null;

/** Asked once: when it fails, the page offers Off at once. */
export const useRolesPosition = () =>
  useQuery({ queryKey: rolesSwitchKey, retry: false, queryFn: async () => (await api.get<{ position: RolesPosition }>("/api/access/state")).position });

export function useRolesOff() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<{ position: "off" }>("/api/project-access/enforcing/off"),
    onSuccess: () => qc.setQueryData(rolesSwitchKey, "off"),
    // Also after an error: the answer can be lost while the server did it.
    onSettled: () => Promise.all([rolesSwitchKey, featureKeys.global("agent_write_boundary"), projectRoleKeys.all].map((queryKey) => qc.invalidateQueries({ queryKey }))),
  });
}
