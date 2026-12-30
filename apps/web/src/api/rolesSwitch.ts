/* The switch of the project roles (CL-853): where it stands, the owner's way out, and the way to Log and On. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError } from "./client";
import type { RoleCountsResponse } from "./types.generated";
import { featureKeys, projectRoleKeys, roleCountsKey, rolesReadyKey, rolesSwitchKey } from "./keys";

/** `null`: crewhub cannot read it. That is not off. */
export type RolesPosition = "off" | "log" | "on" | null;

/** What the server refused was surely not saved: its own sentence. `null`: no answer, or a fault of the server, and then nobody knows. */
export const surelyRefused = (error: unknown): string | null =>
  error instanceof ApiError && ((error.status >= 400 && error.status < 500) || error.code === "unavailable") ? error.message : null;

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

/** What is not right yet. `holds: "log"` holds back Log and On, `"on"` only On. `people`: only people can say that it is done. */
export type RolesMissing = { id: string; sentence: string; holds: "log" | "on"; people: boolean };
/** What still holds back On for an owner who does not wait for a whole day on Log, and from when crewhub watched its writes without a gap. */
export type RolesWithoutDay = { missing: RolesMissing[]; watchedSince: string | null };
export type RolesReady = { position: RolesPosition; revision: number | null; missing: RolesMissing[]; withoutDay?: RolesWithoutDay };
/** Only with the tick: the server refuses one without the other. */
export type RolesTurn = { to: "log" | "on"; revision: number; withoutWholeDay?: true; reason?: string };

/** A question of its own, because it looks at every project: Off never waits for it. */
export const useRolesReady = () =>
  useQuery({ queryKey: rolesReadyKey, retry: false, queryFn: () => api.get<RolesReady>("/api/access/state?missing=true") });

/** For every admin, not only the owner. */
export const useRoleCounts = () =>
  useQuery({ queryKey: roleCountsKey, retry: false, queryFn: () => api.get<RoleCountsResponse>("/api/permissions/role-counts") });

export function useRolesTurn() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: RolesTurn) => api.post<{ position: "log" | "on"; revision: number }>("/api/project-access/enforcing", body),
    onSettled: () => Promise.all([rolesSwitchKey, featureKeys.global("agent_write_boundary"), projectRoleKeys.all].map((queryKey) => qc.invalidateQueries({ queryKey }))),
  });
}
