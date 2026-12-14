/* The auth router's api module: the session (the `me` read), sign-in and sign-out, the profile and the password. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, shouldRetry } from "./client";
import { keys } from "./keys";
import type { LoginRequest, LoginResponse, MeResponse, PasswordChangeRequest, PatchMeRequest } from "./types";

export function useMe() {
  return useQuery({
    queryKey: keys.me,
    /* null = signed out (set by the session-lost handler); a 401 from /me itself is an error answer, not retried. */
    queryFn: () => api.get<MeResponse | null>("/api/auth/me"),
    retry: shouldRetry,
    staleTime: 60_000,
  });
}

export function useLogin() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: LoginRequest) => api.post<LoginResponse>("/api/auth/login", body),
    onSuccess: ({ user }) => {
      qc.clear();
      qc.setQueryData<MeResponse>(keys.me, { principal: user });
      void qc.invalidateQueries({ queryKey: keys.me }); // one read of /me: it says whether this is the desktop app
    },
  });
}

export function useLogout() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<void>("/api/auth/logout"),
    onSettled: () => qc.clear(),
  });
}

export function usePatchMe() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: PatchMeRequest) => api.patch<MeResponse>("/api/auth/me", body),
    onSuccess: (me) => qc.setQueryData<MeResponse | null>(keys.me, (old) => (old?.desktop ? { ...me, desktop: true } : me)),
  });
}

export function useChangePassword() {
  return useMutation({ mutationFn: (body: PasswordChangeRequest) => api.post<void>("/api/auth/password", body) });
}
