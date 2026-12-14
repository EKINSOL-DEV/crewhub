/* The users router's api module: the people of the installation (admins read and change them). */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { keys } from "./keys";
import type { CreateUserRequest, PatchUserRequest, UserResponse, UsersResponse } from "./types";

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
