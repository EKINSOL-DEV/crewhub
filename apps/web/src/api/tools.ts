/* The tools and hosts routers' api module: what the computers reported, and the revoke of a host's report key. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, shouldRetry } from "./client";
import { keys } from "./keys";
import type { ToolsResponse } from "./toolsTypes";

/** Settings → Tools: what the hosts reported (CL-43 O3c). Polled every 30 s while the page is open, besides the `host.reported` event:
    an unchanged report emits no event but still makes its age younger. */
export const TOOLS_POLL_MS = 30_000;
export function useTools(enabled = true) {
  return useQuery({ queryKey: keys.tools, queryFn: () => api.get<ToolsResponse>("/api/tools"), enabled, refetchInterval: TOOLS_POLL_MS, retry: shouldRetry });
}

/** Revoke one report key of a host (admin): it is dead on the host's next request and never revives. */
export function useRevokeHostKey() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ hostId, fingerprint }: { hostId: string; fingerprint: string }) =>
      api.post<void>(`/api/hosts/${encodeURIComponent(hostId)}/keys/${encodeURIComponent(fingerprint)}/revoke`),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.tools }),
  });
}
