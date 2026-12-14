/* The `/api/me/...` preference routes' api module: the notification preferences and do not disturb (CL-13: GET/PATCH /api/me/notifications) and the folded cards of the ticket page
   (CL-525: GET /api/me/panels, PUT /api/me/panels/{panel}). The sidebar's list of projects (GET/PUT /api/me/sidebar) is here too. The session itself is in api/auth.ts, /me/waiting and /me/activity-seen in api/dashboard.ts. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { keys } from "./keys";
import type { NotificationPrefs, PanelPrefs, PatchNotificationsRequest, PutSidebarRequest, SidebarPrefs } from "./types";

export const notificationsKey = ["notifications"] as const;

export function useNotificationPrefs() {
  return useQuery({ queryKey: notificationsKey, queryFn: () => api.get<NotificationPrefs>("/api/me/notifications"), staleTime: 30_000 });
}

export function usePatchNotifications() {
  const qc = useQueryClient();
  return useMutation({
    mutationKey: notificationsKey,
    mutationFn: (body: PatchNotificationsRequest) => api.patch<NotificationPrefs>("/api/me/notifications", body),
    /* With another change still on its way the answer is stale for it: the last one to settle writes. */
    onSuccess: (prefs) => qc.isMutating({ mutationKey: notificationsKey }) <= 1 && qc.setQueryData(notificationsKey, prefs),
    onError: () => qc.invalidateQueries({ queryKey: notificationsKey }),
  });
}

export const panelsKey = ["panels"] as const;

/** The folded cards of the ticket page's side column, read once per session. */
export const usePanelPrefs = () => useQuery({ queryKey: panelsKey, queryFn: () => api.get<PanelPrefs>("/api/me/panels"), staleTime: Infinity, refetchOnWindowFocus: false });

/** Saves one card's folded state (the caller updates the cache itself and puts it back on a failure). */
export const putPanelFolded = (panel: string, folded: boolean) => api.put<PanelPrefs>(`/api/me/panels/${encodeURIComponent(panel)}`, { folded });

export function useSidebarPrefs() {
  return useQuery({ queryKey: keys.sidebar, queryFn: () => api.get<SidebarPrefs>("/api/me/sidebar") });
}

/** Replaces the list. The cache changes synchronously (the sidebar must not lag behind a drag or a key repeat); a
    failure refetches the truth. */
export function usePutSidebar() {
  const qc = useQueryClient();
  const mutation = useMutation({
    scope: { id: "sidebar" }, // saves run one after the other, so the last edit is the last write
    mutationFn: (body: PutSidebarRequest) => api.put<SidebarPrefs>("/api/me/sidebar", body),
    onError: () => qc.invalidateQueries({ queryKey: keys.sidebar }),
  });
  return (body: PutSidebarRequest) => {
    void qc.cancelQueries({ queryKey: keys.sidebar });
    qc.setQueryData<SidebarPrefs>(keys.sidebar, body);
    mutation.mutate(body);
  };
}
