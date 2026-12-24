/* The plugins router's api module (CL-259): the plugin list, the per-project switch, the secrets, and the api helper of one plugin's own routes (`/api/plugins/<id>`). */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, shouldRetry } from "./client";
import { featureStateKeys } from "./keys";
import type { PluginApi } from "../plugins/sdk";
import type { PluginDecisionOut, PluginDecisionRequest, PluginRemovalRequest, PluginReviewOut, PluginReviewsResponse } from "./types";
import type { PluginOut, PluginsResponse, PluginSwitchRequest } from "../plugins/types";

const secretPath = (id: string, name: string) => `/api/plugins/${id}/secrets/${name}`;

export const pluginKeys = {
  all: ["plugins"] as const,
  project: (slug: string) => ["plugins", slug] as const,
  reviews: (slug: string) => ["plugins", slug, "reviews"] as const,
};

/** The installed plugins; with a slug, each carries `enabled` and `revision` for that project. */
export function usePlugins(slug?: string) {
  return useQuery({
    queryKey: slug ? pluginKeys.project(slug) : pluginKeys.all,
    queryFn: () => api.get<PluginsResponse>(slug ? `/api/plugins?project=${encodeURIComponent(slug)}` : "/api/plugins"),
    retry: shouldRetry,
    staleTime: 30_000,
  });
}

/** The plugins that are on for a project (the tabs and cards come from these). */
export function useEnabledPlugins(slug: string): PluginOut[] {
  const q = usePlugins(slug);
  return (q.data?.plugins ?? []).filter((p) => p.enabled);
}

/** A human admin's switch; the revision is the one seen (a stale one is the server's 409). */
export function useSwitchPlugin(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...body }: PluginSwitchRequest & { id: string }) =>
      api.put<PluginOut>(`/api/projects/${encodeURIComponent(slug)}/plugins/${id}`, body),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: featureStateKeys.project(slug) }); // the Features table shows this switch too (CL-849)
      return qc.invalidateQueries({ queryKey: pluginKeys.project(slug) });
    },
  });
}

/* The secret value goes up in one request and is never kept: no cache entry, and the mutation is dropped at once (gcTime 0), so the
   browser holds it only in the field until the answer. The answer carries no value either. */
export function useSetSecret(id: string, name: string) {
  const qc = useQueryClient();
  return useMutation({
    gcTime: 0,
    mutationFn: (value: string) => api.put<PluginOut>(secretPath(id, name), { value }),
    onSettled: () => qc.invalidateQueries({ queryKey: pluginKeys.all }),
  });
}

export function useRemoveSecret(id: string, name: string) {
  const qc = useQueryClient();
  return useMutation({
    gcTime: 0,
    mutationFn: () => api.del<PluginOut>(secretPath(id, name)),
    onSettled: () => qc.invalidateQueries({ queryKey: pluginKeys.all }),
  });
}

/** CL-939: a human admin removes a stored secret that no running plugin reads. One hook for the whole list: the row is gone when the answer is in. */
export function useRemoveKeptSecret() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ pluginId, name }: { pluginId: string; name: string }) => api.del<PluginOut | null>(secretPath(encodeURIComponent(pluginId), encodeURIComponent(name))),
    onSettled: () => qc.invalidateQueries({ queryKey: pluginKeys.all }),
  });
}

/** CL-859: a human admin removes a built-in plugin for the whole installation, or restores it; the revision is the one seen. */
export function useSetBuiltinRemoved() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...body }: PluginRemovalRequest & { id: string }) => api.put<PluginsResponse["builtins"][number]>(`/api/builtin-plugins/${id}/removal`, body),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: featureStateKeys.all });
      return qc.invalidateQueries({ queryKey: pluginKeys.all });
    },
  });
}

/** A human admin lets a built-in plugin be asked again that is paused because it answered too late three times. */
export function useTryBuiltinAgain() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.put<void>(`/api/builtin-plugins/${id}/retry`, {}),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: featureStateKeys.all });
      return qc.invalidateQueries({ queryKey: pluginKeys.all });
    },
  });
}

/** The api helper of one plugin, bound to /api/plugins/<id>. */
export function pluginApi(id: string): PluginApi {
  const base = `/api/plugins/${id}`;
  return {
    get: (path) => api.get(base + path),
    post: (path, body) => api.post(base + path, body),
    put: (path, body) => api.put(base + path, body),
    del: (path) => api.del(base + path),
  };
}

const reviewPath = (slug: string) => `/api/projects/${encodeURIComponent(slug)}/plugins`;

export function usePluginReviews(slug: string) {
  return useQuery({
    queryKey: pluginKeys.reviews(slug),
    queryFn: () => api.get<PluginReviewsResponse>(`${reviewPath(slug)}/access`),
    retry: shouldRetry,
    enabled: slug !== "",
  });
}

/** Send only the decision and what the person saw. The server resolves the project and declaration. */
export function decidePluginAccess(slug: string, row: PluginReviewOut, decision: PluginDecisionRequest["decision"]) {
  const body: PluginDecisionRequest = { decision, revision: row.revision, comparison: row.comparison };
  return api.put<PluginDecisionOut>(`${reviewPath(slug)}/${encodeURIComponent(row.pluginId)}/access/${row.channel}`, body);
}

export function useDecidePluginAccess(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ row, decision }: { row: PluginReviewOut; decision: PluginDecisionRequest["decision"] }) =>
      decidePluginAccess(slug, row, decision),
    retry: false,
    onSettled: () => Promise.all([
      qc.invalidateQueries({ queryKey: pluginKeys.reviews(slug) }),
      qc.invalidateQueries({ queryKey: pluginKeys.all, exact: true }),
    ]),
  });
}
