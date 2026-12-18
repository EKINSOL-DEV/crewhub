/* CL-849: the project's one table of features. It reads `GET /api/projects/{slug}/feature-states` and writes through the route each row names
   (`system`): the four existing writes, with their own permissions, revision checks, audit and disable guards. There is no write of its own.
   Every other screen keeps reading its own source, so a switch refreshes those caches too. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, shouldRetry } from "./client";
import { automationKeys, featureKeys, featureStateKeys, scheduledKeys } from "./keys";
import { pluginKeys } from "./plugins";
import type { CatalogueEntryOut, FeatureCatalogueResponse } from "./types.generated";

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

/** One switch, written through its own system's route with the revision the row showed (a stale one is the server's 409). */
function write(slug: string, entry: CatalogueEntryOut, enabled: boolean): Promise<unknown> {
  const revision = entry.revision ?? 0;
  switch (entry.system) {
    case "features":
      return api.put(`/api/projects/${enc(slug)}/features`, { key: entry.key, value: enabled, revision });
    case "plugins":
      return api.put(`/api/projects/${enc(slug)}/plugins/${enc(entry.key)}`, { enabled, revision });
    case "automations":
      return api.put(`/api/projects/${enc(slug)}/automations/settings`, { enabled, version: revision });
    case "scheduledTasks":
      return api.put(`/api/projects/${enc(slug)}/scheduled-tasks-settings`, { enabled, version: revision });
  }
}

export function useSwitchFeatureState(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ entry, enabled }: { entry: CatalogueEntryOut; enabled: boolean }) => write(slug, entry, enabled),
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
