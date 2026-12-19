/* The users router's api module: the people of the installation (admins read and change them). */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { keys } from "./keys";
import type { CreateUserRequest, PatchUserRequest, RestrictionPreviewResponse, RestrictionResultResponse, UserResponse, UsersResponse } from "./types";

export function useUsers(enabled = true) {
  return useQuery({ queryKey: keys.users, queryFn: () => api.get<UsersResponse>("/api/users"), enabled });
}

export function useCreateUser() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateUserRequest) => api.post<UserResponse>("/api/users", body),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.users }),
  });
}

export function usePatchUser() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...body }: PatchUserRequest & { id: string }) => api.patch<UserResponse>(`/api/users/${encodeURIComponent(id)}`, body),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.users }),
  });
}

/* CL-853 S3: marking a person restricted and converting them back, each previewed first (the preview writes nothing; the
   confirmation carries its hash, and a `stale` answer means something changed: preview again). */
const userPath = (id: string, what: string) => `/api/users/${encodeURIComponent(id)}/${what}`;

export function useRestrictionPreview() {
  return useMutation({ mutationFn: (id: string) => api.post<RestrictionPreviewResponse>(userPath(id, "restriction/preview"), {}) });
}

export function useRestrict() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, hash }: { id: string; hash: string }) => api.post<RestrictionResultResponse>(userPath(id, "restriction"), { hash }),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.users }),
  });
}

export function useConversionPreview() {
  return useMutation({ mutationFn: (id: string) => api.post<RestrictionPreviewResponse>(userPath(id, "conversion/preview"), { roles: [] }) });
}

export function useConvert() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, hash }: { id: string; hash: string }) => api.post<RestrictionResultResponse>(userPath(id, "conversion"), { roles: [], hash }),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.users }),
  });
}
