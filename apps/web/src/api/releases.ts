/* The releases router's api module: its paths, its keys and what its writes refresh. Keys: ["releases", slug], ["release", id], ["features", slug];
   the event stream invalidates the first two (state/events.tsx). Every write also refreshes what a release touches on the board. */
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { invalidateArchive } from "./archive";
import { api } from "./client";
import { ticketKeys, releaseKeys } from "./keys";
import { projectFeaturesQuery } from "./projects";
import { useAuthed } from "./session";
import type {
  ArchivePreviewResponse, CreateReleaseRequest, PatchReleaseRequest, PublishRequestRequest, ReleaseResponse, ReleasesResponse,
} from "./types";
import { sortQuery, type SortState } from "../components/table/sort";
import { readReleasesFlag, releasesEnabled } from "../components/releases/format";

const enc = encodeURIComponent;

/** Whether releases are on for the project. `ready` is false until the answer is known. A missing endpoint (404/405) is
    "not deployed yet": the fallback decides. Any other failure (5xx, network) is `failed`: it never reads as "off"; the
    fallback still shows the tab where it would be on, and the pages show a load error instead of "off". */
export function useReleasesFeature(slug: string): { enabled: boolean; ready: boolean; failed: boolean } {
  const q = useQuery({
    ...projectFeaturesQuery(slug),
    select: (r) => ({ flag: r.available ? readReleasesFlag(r.body) : null }), // not deployed yet: no flag, the fallback decides
    staleTime: 60_000,
    enabled: useAuthed() && slug !== "",
  });
  return {
    enabled: q.data ? releasesEnabled(slug, q.data.flag) : q.isError ? releasesEnabled(slug, null) : false,
    ready: q.isSuccess,
    failed: q.isError,
  };
}

/** The releases of a project, the draft first, then the published ones (newest first), paged by cursor. */
export function useReleases(slug: string, enabled = true, sort: SortState | null = null) {
  return useInfiniteQuery({
    queryKey: sort ? releaseKeys.sorted(slug, sort.col, sort.dir) : releaseKeys.project(slug),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      api.get<ReleasesResponse>(`/api/projects/${enc(slug)}/releases?limit=50${sort ? `&${sortQuery(sort)}` : ""}${pageParam ? `&cursor=${enc(pageParam)}` : ""}`),
    getNextPageParam: (last) => last.nextCursor,
    placeholderData: keepPreviousData,
    enabled: useAuthed() && enabled && slug !== "",
  });
}

/* Every Done ticket a release could take: the "Archive all" list without the carrier tickets of releases (a published
   release's carrier can be archived but never joins a release). Its own key under ["archive-preview", slug], fetched
   fresh each time the form opens. */
export function useReleasePreview(slug: string) {
  return useQuery({
    queryKey: releaseKeys.archivePreview(slug),
    queryFn: () => api.get<ArchivePreviewResponse>(`/api/projects/${enc(slug)}/archive-preview?forRelease=true`),
    staleTime: 0,
    gcTime: 0,
    enabled: useAuthed() && slug !== "",
  });
}

export function useRelease(id: string) {
  return useQuery({
    queryKey: releaseKeys.one(id),
    queryFn: () => api.get<ReleaseResponse>(`/api/releases/${enc(id)}`),
    enabled: useAuthed() && id !== "",
  });
}

/* A release touches its tickets (archived or back), the carrier ticket, the board counts and the archive. */
export function invalidateRelease(qc: QueryClient, slug: string, id?: string) {
  invalidateArchive(qc, slug);
  void qc.invalidateQueries({ queryKey: releaseKeys.project(slug) });
  if (id) void qc.invalidateQueries({ queryKey: releaseKeys.one(id) });
  void qc.invalidateQueries({ queryKey: ticketKeys.all });
}

export function useCreateRelease(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateReleaseRequest) => api.post<ReleaseResponse>(`/api/projects/${enc(slug)}/releases`, body),
    onSettled: (data) => invalidateRelease(qc, slug, data?.release.id),
  });
}

export function usePatchRelease(slug: string, id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: PatchReleaseRequest) => api.patch<ReleaseResponse>(`/api/releases/${enc(id)}`, body),
    onSuccess: (data) => qc.setQueryData(releaseKeys.one(id), data),
    onSettled: () => invalidateRelease(qc, slug, id),
  });
}

export function useRequestPublish(slug: string, id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: PublishRequestRequest) => api.post<ReleaseResponse>(`/api/releases/${enc(id)}/publish-request`, body),
    onSuccess: (data) => qc.setQueryData(releaseKeys.one(id), data),
    onSettled: () => invalidateRelease(qc, slug, id),
  });
}

export function useWithdrawPublishRequest(slug: string, id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (revision: number) => api.del<ReleaseResponse>(`/api/releases/${enc(id)}/publish-request?revision=${revision}`),
    onSuccess: (data) => qc.setQueryData(releaseKeys.one(id), data),
    onSettled: () => invalidateRelease(qc, slug, id),
  });
}

/** CL-955: an admin has the report written that was given up. The answer is the release, without that notice. */
export function useWriteReleaseReport(slug: string, id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<ReleaseResponse>(`/api/releases/${enc(id)}/report`, {}),
    onSuccess: (data) => qc.setQueryData(releaseKeys.one(id), data),
    onSettled: () => invalidateRelease(qc, slug, id),
  });
}

export function useDeleteRelease(slug: string, id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (revision: number) => api.del<void>(`/api/releases/${enc(id)}?revision=${revision}`),
    onSettled: () => invalidateRelease(qc, slug, id),
  });
}
