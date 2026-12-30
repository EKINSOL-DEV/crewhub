/* CL-291: the models a program reports (GET /api/models, any signed-in user): a HELP for choosing, never a whitelist. */
import { skipToken, useQuery } from "@tanstack/react-query";
import { api } from "./client";
import { miscKeys } from "./keys";
import type { ModelOut, ModelsResponse } from "./types";

/** The list, or `null` while unknown or when the server does not have the route (an older server): the page then takes a model as free text. */
export function useModels(enabled = true): ModelOut[] | null {
  const q = useQuery({ queryKey: miscKeys.models, queryFn: async () => (await api.get<ModelsResponse>("/api/models")).models, enabled, retry: false, staleTime: 10 * 60_000 });
  return q.data ?? null;
}

/** Whether reading that list failed (or this server has no such list): it asks nothing itself, it only looks at what `useModels` got. */
export function useModelsFailed(): boolean {
  return useQuery<ModelOut[]>({ queryKey: miscKeys.models, queryFn: skipToken }).isError;
}
