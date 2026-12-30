/* The installation-wide feature routes' api module: `/api/features/global/{key}` (the flags and limits the owner sets: bubbles, lane wakes, the write boundary,
   the agent limit, the gate slots), `/api/capacity` (what the agent limit is measured against) and `/api/health` (what the server holds now for the lane wakes).
   Keys: ["global-feature", key], ["capacity"], ["health", "lane-wakes"]. A project's own feature flags are in api/projects.ts. */
import { useQuery } from "@tanstack/react-query";
import { useSession } from "../state/session";
import { api, ApiError, shouldRetry } from "./client";
import { healthKeys, featureKeys } from "./keys";
import type { CapacityResponse, FeatureOut, GlobalFeatureKey, GlobalFeatureResponse, HealthResponse, PutGlobalFeatureRequest } from "./types";

export const globalFeaturePath = (key: GlobalFeatureKey) => `/api/features/global/${key}`;
export const globalFeatureKey = (key: GlobalFeatureKey) => featureKeys.global(key);

/** The setting as it is stored, and why it does not decide now (`held`), when that is so. */
export type StoredFeature = FeatureOut & Partial<Pick<GlobalFeatureResponse, "held">>;
export const storedFeature = ({ feature, held }: GlobalFeatureResponse): StoredFeature => (held ? { ...feature, held } : feature);

/** One global feature, read with its 404 as "this older installation has no such setting" (`null`), never as an error. */
export const globalFeatureQuery = (key: GlobalFeatureKey) => ({
  queryKey: globalFeatureKey(key),
  retry: shouldRetry,
  queryFn: async (): Promise<StoredFeature | null> => {
    try { return storedFeature(await api.get<GlobalFeatureResponse>(globalFeaturePath(key))); }
    catch (error) { if (error instanceof ApiError && error.status === 404) return null; throw error; }
  },
});
export const useGlobalFeature = (key: GlobalFeatureKey) => useQuery(globalFeatureQuery(key));

/** The owner's save of one global feature (a compare-and-swap on the revision seen). */
export const putGlobalFeature = (key: GlobalFeatureKey, body: PutGlobalFeatureRequest) => api.put<GlobalFeatureResponse>(globalFeaturePath(key), body);

export const capacityKey = featureKeys.capacity;

/** The server's thread count, the suggestion, the limits and the live count. Admins and operators only: anyone else gets no query. */
export function useCapacity() {
  const { isAdmin } = useSession();
  return useQuery({
    queryKey: capacityKey,
    enabled: isAdmin,
    retry: shouldRetry,
    refetchInterval: 15_000, // the live count moves without any action of this page
    queryFn: () => api.get<CapacityResponse>("/api/capacity"),
  });
}

/** What the server holds NOW for the lane wakes (GET /api/health `laneWakes`, given to the owner only). */
export function useLaneWakesHealth(enabled: boolean) {
  return useQuery({
    queryKey: healthKeys.laneWakes,
    enabled,
    retry: false,
    queryFn: async () => {
      const health = await api.get<HealthResponse>("/api/health");
      return { setup: health.laneWakes ?? null, forcedOff: health.laneWakesForcedOff === true };
    },
  });
}
