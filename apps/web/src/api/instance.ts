/* CL-582: the instance's subtitle and mark colour (services/api/.../api/routers/instance.py). The hooks of its two small bodies. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { miscKeys } from "./keys";
import type { InstanceBrand } from "./types";

// InstanceBrand is generated from the contract (CL-610.2): `subtitle` at most 24 characters, "" = none; `markColour` "#rrggbb" (lower case) or "" = the default colour.
export type { InstanceBrand } from "./types";

/** CL-582: the instance's subtitle and mark colour. PUBLIC (the login page shows it before sign-in); a failed read is "no brand", never an error to show. */
export function useInstanceBrand() {
  return useQuery({ queryKey: miscKeys.instanceBrand, queryFn: () => api.get<InstanceBrand>("/api/instance/brand"), retry: false, staleTime: 60_000 });
}
/** The owner saves both values (an empty one clears it); the answer is what is stored. */
export function useSetInstanceBrand() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: InstanceBrand) => api.put<InstanceBrand>("/api/instance/brand", body),
    onSuccess: (done) => qc.setQueryData<InstanceBrand>(miscKeys.instanceBrand, done),
  });
}
