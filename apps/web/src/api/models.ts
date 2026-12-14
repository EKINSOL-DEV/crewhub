/* CL-291: the models a program reports (GET /api/models, any signed-in user): a HELP for choosing, never a whitelist. */
import { useQuery } from "@tanstack/react-query";
import { api } from "./client";
import { miscKeys } from "./keys";
import type { ModelOut, ModelsResponse } from "./types";

/** The list, or `null` while unknown or when the server does not have the route (an older server): the page then takes a model as free text. */
export function useModels(enabled = true): ModelOut[] | null {
  const q = useQuery({ queryKey: miscKeys.models, queryFn: async () => (await api.get<ModelsResponse>("/api/models")).models, enabled, retry: false, staleTime: 10 * 60_000 });
  return q.data ?? null;
}
