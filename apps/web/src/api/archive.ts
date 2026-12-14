/* The project archive's api module (`/api/projects/{slug}/archive`, `archive-preview`, `archive-done`). Keys ["archive", slug, qs], ["archive-preview", slug]. One ticket's archive and
   unarchive are the tickets router's (components/board/queries.ts). `invalidateArchive` is the keys an archive or unarchive touches (the event stream does the same for other
   people's changes); used by the board's archive writes and by the releases router's writes (api/releases.ts). */
import { keepPreviousData, useInfiniteQuery, useMutation, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { ticketListKeys, boardKeys, archiveKeys, activityKeys } from "./keys";
import { projectKeys } from "./projects";
import { useAuthed } from "./session";
import type { ArchiveDoneRequest, ArchiveDoneResponse, ArchivePreviewResponse, ArchiveResponse } from "./types";
import { withQuery } from "./urls";

const enc = encodeURIComponent;

export function invalidateArchive(qc: QueryClient, slug: string) {
  for (const key of [boardKeys.project(slug), ticketListKeys.all, projectKeys.all, archiveKeys.project(slug), archiveKeys.preview(slug), activityKeys.all]) void qc.invalidateQueries({ queryKey: key });
}

/* The Archive tab: archived tickets of one project, newest archive first, filtered on the server and paged by cursor.
   `qs` is the filter part of the query (kind, assignee, q, release). Key ["archive", slug, qs]. */
export function useArchive(slug: string, qs: string) {
  return useInfiniteQuery({
    queryKey: archiveKeys.list(slug, qs),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      api.get<ArchiveResponse>(withQuery(`/api/projects/${enc(slug)}/archive?limit=50${pageParam ? `&cursor=${enc(pageParam)}` : ""}`, qs)),
    getNextPageParam: (last) => last.nextCursor,
    placeholderData: keepPreviousData,
    enabled: useAuthed(),
  });
}

/* Everything "Archive all" would take, board filters and the 30-day window ignored. Always fetched fresh. */
export const fetchArchivePreview = (qc: QueryClient, slug: string) =>
  qc.fetchQuery({ queryKey: archiveKeys.preview(slug), queryFn: () => api.get<ArchivePreviewResponse>(`/api/projects/${enc(slug)}/archive-preview`), staleTime: 0 });

/* One archive-all: posts the previewed `{id, version}` snapshot. A `snapshot_stale` is the caller's cue to preview again. */
export function useArchiveDone(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: ArchiveDoneRequest) => api.post<ArchiveDoneResponse>(`/api/projects/${enc(slug)}/archive-done`, body),
    onSettled: () => invalidateArchive(qc, slug),
  });
}
