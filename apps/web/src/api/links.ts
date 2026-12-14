/* The link types' api module (`GET /api/links/types`): the server serves the types and the web compiles their patterns (links/registry.ts). */
import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { api } from "./client";
import { useProjects } from "./projects";
import type { LinkTypesResponse } from "./types";

export const linkTypesKey = ["link-types"] as const;

/** The link types (`GET /api/links/types`), loaded once per session and reloaded when the server says they changed.
    The ticket type's pattern is made of the project keys, so a new or renamed key changes it: the projects list carries
    the same `linkTypesVersion` as the types response, and a mismatch (a key was added elsewhere, or while the stream was
    down: the projects query refetches on every reconnect) makes this refetch. Without it a new key stays plain text. */
export function useLinkTypes() {
  const types = useQuery({
    queryKey: linkTypesKey,
    queryFn: () => api.get<LinkTypesResponse>("/api/links/types"),
    staleTime: Infinity,
  });
  const served = useProjects().data?.linkTypesVersion;
  const held = types.data?.version;
  const { refetch } = types;
  useEffect(() => {
    if (served && held && served !== held) void refetch();
  }, [served, held, refetch]);
  return types;
}
