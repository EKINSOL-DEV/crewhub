/* CL-246 / CL-269 piece C: the owner's terminal logins and the owner requests (routes of services/api/.../cli_logins.py and owner_requests.py, JSON camelCase).
   Partly hand-mirrored here like toolsTypes.ts. Every route is owner-only (a browser session); the server enforces it, the web never asks without `enabled`. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, shouldRetry } from "./client";
import type { LoginsResponse, OwnerRequestOut } from "./types";

export interface CodeOut { codeId: string; code: string; expiresAt: string }
// LoginOut and LoginsResponse are generated from the contract (CL-610.2).
export type { LoginOut, LoginsResponse } from "./types";

/** The frozen card the server built at submit, kept as the object it is: `v`, `operation`, `title`, `target` (an OBJECT such as `{project: slug}` or `{agent: name}`), `fields`, `before`,
    `after`, `warnings`, `terminal`, `requestedAt`, `expiresAt`, and what later operations add (`panePending`, ...). The web renders ALL of it, recursively, in the order received. */
export type OwnerCard = Record<string, unknown>
// OwnerRequestOut is generated from the contract (CL-610.2); its `card` is an OwnerCard.
export type { OwnerRequestOut } from "./types";

const loginsKey = ["cli-logins"] as const;
export const ownerPendingKey = ["owner-requests", "pending"] as const;

export function useCliLogins(enabled: boolean) {
  return useQuery({ queryKey: loginsKey, enabled, retry: shouldRetry, refetchInterval: 30_000, queryFn: async () => (await api.get<LoginsResponse>("/api/cli-logins")).logins });
}

/** The code is kept ONLY in this mutation's memory: the caller `reset()`s it when it is dropped. Never stored anywhere else. */
export function useCreateCode() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: (password: string) => api.post<CodeOut>("/api/cli-logins/codes", { password }), onSettled: () => void qc.invalidateQueries({ queryKey: loginsKey }) });
}
export function useRevokeLogin() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: (id: string) => api.post<void>(`/api/cli-logins/${encodeURIComponent(id)}/revoke`), onSettled: () => void qc.invalidateQueries({ queryKey: loginsKey }) });
}
export function useRevokeAllLogins() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: () => api.post<{ revoked: number }>("/api/cli-logins/revoke-all"), onSettled: () => void qc.invalidateQueries({ queryKey: loginsKey }) });
}

/** The requests waiting for the owner (no live event yet): every 5 s, every 2 s while one is on screen, never in a hidden tab; nothing at all for a non-owner. */
export function usePendingOwnerRequests(enabled: boolean) {
  return useQuery({
    queryKey: ownerPendingKey,
    enabled,
    retry: shouldRetry,
    refetchIntervalInBackground: false,
    refetchInterval: (q) => (typeof document !== "undefined" && document.visibilityState === "hidden" ? false : (q.state.data?.length ?? 0) > 0 ? 2000 : 5000),
    queryFn: async () => (await api.get<{ requests: OwnerRequestOut[] }>("/api/owner-requests/pending")).requests,
  });
}
export function useDecideOwnerRequest() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, decision }: { id: string; decision: "approve" | "decline" }) => api.post<{ request: OwnerRequestOut }>(`/api/owner-requests/${encodeURIComponent(id)}/${decision}`),
    onSettled: () => void qc.invalidateQueries({ queryKey: ownerPendingKey }),
  });
}
