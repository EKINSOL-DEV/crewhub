/* CL-849: the project's one table of features. It reads `GET /api/projects/{slug}/feature-states`. CL-851: it writes through one route,
   `PUT /api/projects/{slug}/features/{id}`; the server calls the system that owns the feature, with its own permissions, revision check, audit
   and disable guards. Every other screen keeps reading its own source, so a switch refreshes those caches too. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, shouldRetry } from "./client";
import { automationKeys, featureKeys, featureStateKeys, scheduledKeys } from "./keys";
import { pluginKeys } from "./plugins";
import type { CatalogueEntryOut, FeatureCatalogueResponse, PutFeatureStateRequest } from "./types.generated";

const enc = encodeURIComponent;

/** The project's switches, in the server order (the inventory's). A setting or a fact is not a row of the table. */
export function useFeatureStates(slug: string) {
  return useQuery({
    queryKey: featureStateKeys.project(slug),
    queryFn: () => api.get<FeatureCatalogueResponse>(`/api/projects/${enc(slug)}/feature-states`),
    retry: shouldRetry,
    select: (r) => r.entries.filter((e) => e.kind === "switch"),
  });
}

/** One switch, written through the ONE route with the revision the row showed (a stale one is the server's 409). The server finds the system that owns the feature. */
function write(slug: string, entry: CatalogueEntryOut, enabled: boolean, listens: boolean): Promise<unknown> {
  const body: PutFeatureStateRequest = { enabled, revision: entry.revision ?? 0, listens };
  return api.put(`/api/projects/${enc(slug)}/features/${enc(entry.id)}`, body);
}

export function useSwitchFeatureState(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ entry, enabled, listens }: { entry: CatalogueEntryOut; enabled: boolean; listens: boolean }) => write(slug, entry, enabled, listens),
    /* The promise is returned: the mutation stays pending (the row stays disabled) until the table has reloaded, so it never shows the old value as clickable. */
    onSettled: () => {
      // the screens that read a source themselves
      void qc.invalidateQueries({ queryKey: featureKeys.project(slug) });
      void qc.invalidateQueries({ queryKey: pluginKeys.project(slug) });
      void qc.invalidateQueries({ queryKey: automationKeys.project(slug) });
      void qc.invalidateQueries({ queryKey: scheduledKeys.project(slug) });
      return qc.invalidateQueries({ queryKey: featureStateKeys.project(slug) });
    },
  });
}
