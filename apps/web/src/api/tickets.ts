/* The tickets router's api module for the ticket page (`/api/tickets/{ref}` and what hangs under it). Every key starts with ["ticket", ref] so the live-event invalidation of
   ["ticket", ref] (PLAN §9) refreshes the ticket, its comments and its history together. */
import { keepPreviousData, useInfiniteQuery, useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo } from "react";
import { invalidateArchive } from "./archive";
import { api, ApiError, shouldRetry } from "./client";
import { ticketKeys, ticketListKeys, boardKeys, waitingKeys } from "./keys";
import { useAuthed } from "./session";
import type {
  RichBody,
  CommentResponse, CommentsResponse, ReadMarkResponse, CreateCommentRequest, CreateTicketRequest, DetectLinksResponse, HistoryResponse,
  LinkResponse, MoveTicketRequest, MoveTicketResponse, PatchTicketRequest,
  GrillResponse, ProgressResponse, TicketResponse,
  ArchiveTicketRequest, ParkRequest, ProgressItem, Ticket, TicketContextResponse, TicketsResponse, TicketRequestOut,
} from "./types";
import { withQuery } from "./urls";
import { filtersQuery, type TicketFilters } from "../components/board/filters";
import { sortQuery, type SortState } from "../components/table/sort";
import { pickLatest } from "../components/ticket/latest";
import { parseTicketQuery, type TicketQuery } from "../components/ticket/ticket-query";
import type { PickedTicket, TicketScope } from "../components/ticket/TicketPicker";

export const HISTORY_LIMIT = 20;
export const COMMENTS_LIMIT = 50;
export const PROGRESS_LIMIT = 20;

const enc = encodeURIComponent;

/* The tickets router's paths: the list/create (`/api/tickets`), one ticket (by key or id) and what hangs under it (`move`, `comments`, `progress`, `history`, `park`, `archive`, ...). */
export const ticketsPath = "/api/tickets";
export const ticketPath = (ref: string) => `/api/tickets/${enc(ref)}`;
export const ticketPartPath = (ref: string, part: string) => `/api/tickets/${enc(ref)}/${part}`;

export const tk = {
  ticket: ticketKeys.one,
  comments: ticketKeys.comments,
  history: ticketKeys.history,
  progress: ticketKeys.progress,
  grill: ticketKeys.grill,
};

export function useTicket(ref: string) {
  return useQuery({
    queryKey: tk.ticket(ref),
    queryFn: () => api.get<TicketResponse>(`/api/tickets/${enc(ref)}`),
    /* A missing ticket is an answer, not something to retry. */
    retry: shouldRetry,
  });
}

/* CL-524: the threads come newest first (by their latest comment), each thread's own comments oldest first; `remainingThreads` counts the threads after a page. */
export function useComments(ref: string) {
  return useInfiniteQuery({
    queryKey: tk.comments(ref),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      /* hideGrill (CL-260): a grill's questions and their answers are the Grill card's, not the thread's (the CLI reads them all) */
      api.get<CommentsResponse>(`/api/tickets/${enc(ref)}/comments?limit=${COMMENTS_LIMIT}&hideGrill=true&order=newest${pageParam ? `&cursor=${enc(pageParam)}` : ""}`),
    getNextPageParam: (last) => last.nextCursor ?? undefined,
  });
}

export function useHistory(ref: string, enabled: boolean) {
  return useInfiniteQuery({
    queryKey: tk.history(ref),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      api.get<HistoryResponse>(`/api/tickets/${enc(ref)}/history?limit=${HISTORY_LIMIT}${pageParam ? `&cursor=${enc(pageParam)}` : ""}`),
    getNextPageParam: (last) => last.nextCursor ?? undefined,
    enabled,
  });
}

/* The agents' short status lines, newest first. Under ["ticket", ref] like the rest: a `ticket.progress` event
   (which carries the ticket) invalidates it together with the ticket. */
export function useProgress(ref: string, enabled: boolean) {
  return useInfiniteQuery({
    queryKey: tk.progress(ref),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      api.get<ProgressResponse>(`/api/tickets/${enc(ref)}/progress?limit=${PROGRESS_LIMIT}${pageParam ? `&cursor=${enc(pageParam)}` : ""}`),
    getNextPageParam: (last) => last.nextCursor ?? undefined,
    enabled,
  });
}

/* The link plugin registry: labels and chip templates come from the server, never from a web-side list. */
export { useLinkTypes } from "./links";

export function detectLinks(text: string) {
  return api.post<DetectLinksResponse>("/api/links/detect", { text });
}

export function usePatchTicket(ref: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: PatchTicketRequest) => api.patch<TicketResponse>(`/api/tickets/${enc(ref)}`, body),
    onSuccess: async (res) => {
      /* A refetch that started before this answer would land after it and put the old version back. */
      await qc.cancelQueries({ queryKey: tk.ticket(ref), exact: true }); // the detail only: not the tabs' and latest-activity queries under it
      qc.setQueryData(tk.ticket(ref), res);
      void qc.invalidateQueries({ queryKey: tk.history(ref) });
    },
    onError: (e) => {
      if (e instanceof ApiError && e.status === 409) void qc.invalidateQueries({ queryKey: tk.ticket(ref) });
    },
  });
}

export function useMoveTicket(ref: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: MoveTicketRequest) => api.post<MoveTicketResponse>(`/api/tickets/${enc(ref)}/move`, body),
    onSuccess: async ({ ticket }) => {
      await qc.cancelQueries({ queryKey: tk.ticket(ref), exact: true }); // the detail only: not the tabs' and latest-activity queries under it
      /* Optimistic: the move answer has no waitingOn, and the invalidation below fetches the real ticket. */
      qc.setQueryData<TicketResponse>(tk.ticket(ref), (cur) =>
        cur ? { ticket: { ...cur.ticket, status: ticket.status, pluginStatus: ticket.pluginStatus, position: ticket.position, version: ticket.version, waitingOn: ticket.status === "done" ? null : cur.ticket.waitingOn } } : cur,
      );
      void qc.invalidateQueries({ queryKey: tk.ticket(ref) });
      void qc.invalidateQueries({ queryKey: waitingKeys.all });
      void qc.invalidateQueries({ queryKey: tk.history(ref) });
    },
    onError: (e) => {
      if (e instanceof ApiError && e.status === 409) void qc.invalidateQueries({ queryKey: tk.ticket(ref) });
    },
  });
}

export function usePostComment(ref: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateCommentRequest) => api.post<CommentResponse>(`/api/tickets/${enc(ref)}/comments`, body),
    onSuccess: () => void qc.invalidateQueries({ queryKey: tk.ticket(ref) }),
  });
}

/* CL-524 step 2: the person has seen the comments up to `upTo` (a comment's `seq`). Nothing is refetched: the page keeps the mark it opened with (the line "New since your
   last visit" must not vanish while it is read), the next visit reads the new one. A failure is silent: the mark is a convenience. */
export function usePostRead(ref: string) {
  return useMutation({
    mutationFn: (upTo: number) => api.post<ReadMarkResponse>(`/api/tickets/${enc(ref)}/read`, { upTo }),
  });
}

/* Detect on the server, then attach every match. Returns how many links were found (0 = nothing detected); one that is already on the ticket counts as present. */
export function useAddLinks(ref: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (text: string) => {
      const { matches } = await detectLinks(text);
      for (const m of matches) {
        try {
          await api.post<LinkResponse>(`/api/tickets/${enc(ref)}/links`, { type: m.type, ref: m.ref });
        } catch (e) {
          /* 409 = the ticket already has this link: fine, go on with the other matches. */
          if (!(e instanceof ApiError && e.status === 409)) throw e;
        }
      }
      return matches.length;
    },
    onSettled: () => void qc.invalidateQueries({ queryKey: tk.ticket(ref) }),
  });
}

export function useRemoveLink(ref: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (linkId: string) => api.del<void>(`/api/tickets/${enc(ref)}/links/${enc(linkId)}`),
    onSuccess: () => void qc.invalidateQueries({ queryKey: tk.ticket(ref) }),
  });
}

/* Blocked-by relations (CL-44): the answer is the blocked ticket's fresh detail; the other ticket's page refetches on its own. */
export function useAddBlocker(ref: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (by: string) => api.post<TicketResponse>(`/api/tickets/${enc(ref)}/blockers`, { by }),
    onSuccess: (res) => {
      qc.setQueryData(tk.ticket(ref), res);
      void qc.invalidateQueries({ queryKey: tk.ticket(ref) });
    },
  });
}

/** The other direction (T68): this ticket (`key`) blocks `other`. Both tickets are read again. */
export function useAddBlocking(ref: string, key: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (other: string) => api.post<TicketResponse>(`/api/tickets/${enc(other)}/blockers`, { by: key }),
    onSuccess: (_res, other) => {
      void qc.invalidateQueries({ queryKey: tk.ticket(other) });
      return qc.invalidateQueries({ queryKey: tk.ticket(ref) });
    },
  });
}

export function useRemoveBlocker(ref: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (by: string) => api.del<void>(`/api/tickets/${enc(ref)}/blockers/${enc(by)}`),
    onSuccess: () => void qc.invalidateQueries({ queryKey: tk.ticket(ref) }),
  });
}

export function useCreateTicket() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateTicketRequest) => api.post<TicketResponse>("/api/tickets", body),
    onSuccess: (res) => {
      qc.setQueryData(tk.ticket(res.ticket.key), res);
      for (const k of ["board", "tickets", "projects", "activity"]) void qc.invalidateQueries({ queryKey: [k] });
    },
  });
}

/* CL-245 Grill: the questions of a grill ticket with their answers. Under ["ticket", ref] like the rest: a comment event of the
   ticket refreshes it (an answer is a comment). */
export function useGrill(ref: string, enabled: boolean) {
  return useQuery({ queryKey: tk.grill(ref), queryFn: () => api.get<GrillResponse>(`/api/tickets/${enc(ref)}/grill`), enabled, retry: shouldRetry });
}

/** What a person from outside asked, for a ticket that began as their request (CL-856). Read again each time: a file can be gone. */
export function useTicketRequest(ref: string, enabled: boolean) {
  return useQuery({ queryKey: ticketKeys.request(ref), queryFn: () => api.get<TicketRequestOut>(ticketPartPath(ref, "request")), enabled, staleTime: 0, retry: shouldRetry,
    refetchInterval: (query) => query.state.data?.gone.traces ? 10_000 : false });
}

/** Which saved answer a person had before them: its comment, and when that was changed. */
export interface AnswerSeen { answerCommentId: string; editedAt: string | null }

/** Saving an answer (a new one, or a change before it was sent) and sending the answers so far; both return the grill as it is now. */
export function useGrillWrites(ref: string) {
  const qc = useQueryClient();
  const refresh = (data: GrillResponse) => {
    qc.setQueryData(tk.grill(ref), data);
    void qc.invalidateQueries({ queryKey: tk.comments(ref) });
    void qc.invalidateQueries({ queryKey: tk.ticket(ref), exact: true });
  };
  const answer = useMutation({
    /* CL-253: a rich answer sends the editor's envelope as `body`; a chosen option is plain `text`. `startedFrom`: the saved answer this one began from, so the server refuses when another one stands there now */
    mutationFn: ({ position, text, body, chosen, startedFrom }: { position: number; text?: string; body?: RichBody; chosen?: string[]; startedFrom: AnswerSeen | null }) =>
      api.post<GrillResponse>(`/api/tickets/${enc(ref)}/grill/${position}/answer`, { startedFrom, ...(chosen ? { chosen } : {}), ...(body ? { body } : text !== undefined ? { text } : {}) }),
    onSuccess: refresh,
  });
  const send = useMutation({ mutationFn: () => api.post<GrillResponse>(`/api/tickets/${enc(ref)}/grill/send`), onSuccess: refresh });
  return { answer, send };
}

/* CL-373 b: tick or untick one line of a list a rule put on the ticket (a person only; the server refuses an agent key). The answer is the
   ticket itself: it goes straight into the cache, so the line moves at once and the list on screen is the server's. */
export function useTickChecklistItem(ref: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { checklistId: string; itemId: string; done: boolean }) =>
      api.put<TicketResponse>(`/api/tickets/${enc(ref)}/checklists/${enc(v.checklistId)}/items/${enc(v.itemId)}`, { done: v.done }),
    onSuccess: (res) => qc.setQueryData(tk.ticket(ref), res),
    onSettled: () => void qc.invalidateQueries({ queryKey: tk.ticket(ref) }),
  });
}

export function useTicketList(slug: string, filters: TicketFilters, sort: SortState | null = null) {
  const qs = [filtersQuery(filters), sortQuery(sort)].filter(Boolean).join("&");
  return useInfiniteQuery({
    queryKey: ticketListKeys.list(slug, qs),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      api.get<TicketsResponse>(withQuery(`${ticketsPath}?project=${enc(slug)}&limit=50${pageParam ? `&cursor=${enc(pageParam)}` : ""}`, qs)),
    getNextPageParam: (last) => last.nextCursor,
    placeholderData: keepPreviousData,
    enabled: useAuthed(),
  });
}

/* Archive one Done ticket, or unarchive one; both send the version the caller saw. The callbacks live on the mutation, not on
   `mutate()`, so they still run when the menu or row that started it is gone by then (the card leaves its column). */
export type ArchiveVars = { id: string; key: string; slug: string; version: number; closedAt?: string | null };

export function useArchiveTicket(kind: "archive" | "unarchive", onSuccess: (v: ArchiveVars) => void, onError: (e: unknown) => void) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: ArchiveVars) => api.post<TicketResponse>(ticketPartPath(v.id, kind), { version: v.version } satisfies ArchiveTicketRequest),
    onSuccess: (_data, v) => onSuccess(v),
    onError,
    onSettled: (_data, _err, v) => {
      invalidateArchive(qc, v.slug);
      void qc.invalidateQueries({ queryKey: ticketKeys.one(v.id) });
      void qc.invalidateQueries({ queryKey: ticketKeys.one(v.key) });
    },
  });
}

/** The newest progress line of a ticket (workers' lines included), or null when it has none. */
export function useLatestProgress(ref: string): { line: ProgressItem | null; ready: boolean } {
  const q = useQuery({
    queryKey: latestKeys.progress(ref),
    queryFn: async () => (await api.get<ProgressResponse>(`${ticketPartPath(ref, "progress")}?limit=1`)).progress[0] ?? null,
    staleTime: 30_000, // a tab switch does not ask again; the `ticket.progress` event refreshes it at once
    enabled: useAuthed() && ref !== "",
  });
  return { line: q.data ?? null, ready: q.isSuccess };
}

/* CL-159: the two writes of a parked ticket; the answer goes into the cache at once and the lists that show the ticket are read again. */
function useSettle() {
  const qc = useQueryClient();
  return (ticket: Ticket) => {
    qc.setQueryData<TicketResponse>(tk.ticket(ticket.key), { ticket });
    for (const key of [boardKeys.project(ticket.project.slug), ticketListKeys.project(ticket.project.slug), ticketKeys.one(ticket.id), ticketKeys.one(ticket.key)]) void qc.invalidateQueries({ queryKey: key });
  };
}

export function usePark(key: string) {
  const settle = useSettle();
  return useMutation({
    mutationFn: (body: ParkRequest) => api.put<TicketResponse>(ticketPartPath(key, "park"), body),
    onSuccess: (res) => settle(res.ticket),
  });
}

export function useUnpark(key: string) {
  const settle = useSettle();
  return useMutation({
    mutationFn: (version: number) => api.del<TicketResponse>(`${ticketPartPath(key, "park")}?version=${version}`),
    onSuccess: (res) => settle(res.ticket),
  });
}

/* The latest activity of one ticket (the board peek and the ticket page's strip): the three newest items, one per source; `pickLatest` (components/ticket/latest.ts) chooses. */
export const latestKeys = {
  /* Under the keys the live events already invalidate: `ticket.progress` refreshes ["ticket", key, "progress"], any other ticket
     event ["ticket", key] (state/events.tsx), so each of these follows the tab it summarises. */
  /* The Overview's latest status line (overview/queries.ts) sits under this very key and holds the same value, the newest line or
     null, so the two share one cache entry. */
  progress: ticketKeys.latestProgress,
  history: ticketKeys.latestHistory,
  comment: ticketKeys.latestComment,
};

/** `enabled` gates every request (the board asks only after its hover delay). The last-comment read is skipped for a ticket
 *  without comments. A source that fails counts as "nothing from it", the others still answer. */
export function useLatestActivity(ref: string, ticketId: string, commentCount: number, enabled: boolean, staleTime = 30_000, preferComment = false) {
  const [progress, history, comment] = useQueries({
    queries: [
      {
        queryKey: latestKeys.progress(ref),
        queryFn: async ({ signal }) => (await api.get<ProgressResponse>(`${ticketPartPath(ref, "progress")}?limit=1`, signal)).progress[0] ?? null,
        enabled,
        staleTime,
        retry: shouldRetry,
      },
      {
        queryKey: latestKeys.history(ref),
        queryFn: ({ signal }) => api.get<HistoryResponse>(`${ticketPartPath(ref, "history")}?limit=1`, signal),
        enabled,
        staleTime,
        retry: shouldRetry,
      },
      {
        queryKey: latestKeys.comment(ref),
        queryFn: ({ signal }) => api.get<TicketContextResponse>(`/api/activity/context?ticket=${enc(ticketId)}`, signal),
        enabled: enabled && commentCount > 0,
        staleTime,
        retry: false,
      },
    ],
  });
  const settled = [progress, history, commentCount > 0 ? comment : null].every((q) => q === null || !q.isPending);
  /* CL-250: memoised on the three sources' data. `pickLatest` builds a new object, and the board peek's layout effect depends on it and sets
     state: with a new identity on every render of the card, that effect re-ran (and set state again) on every render of the card. */
  const latest = useMemo(
    () => pickLatest(progress.data ?? undefined, history.data?.history[0], comment.data?.items[0]?.lastComment, preferComment),
    [progress.data, history.data, comment.data, preferComment],
  );
  return { latest, pending: enabled && !settled, failed: progress.isError && history.isError && (commentCount === 0 || comment.isError) };
}

/* The ticket searches: the picker's matches, the top bar's search and the sidebar's status strips. They share `exactTicket`: the list answers newest update first and stops at
   its limit, so a key typed in full is also asked for by its key. */

/* More than is shown: the order is settled by the caller, and the excluded tickets are taken out there, so that many more are asked. */
const PICKER_FETCH = 50;
const PICKER_FETCH_MAX = 200;

/* The ticket with exactly this key, when it exists and is in the scope. The list answers newest update first and stops at
   the limit: CL-1 would drown in CL-10 … CL-199 without its own question. */
export async function exactTicket(key: string, scope?: TicketScope): Promise<PickedTicket | null> {
  let res: TicketResponse;
  try {
    res = await api.get<TicketResponse>(ticketPath(key));
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) return null;
    throw e;
  }
  const t = res.ticket;
  if (t.archivedAt || (scope && t.project.slug !== scope.project) || (scope?.milestone === "none" && t.milestone)) return null;
  return t;
}

export function useTicketMatches(query: TicketQuery | null, scope: TicketScope | undefined, excluded: number) {
  const limit = Math.min(PICKER_FETCH_MAX, PICKER_FETCH + excluded);
  return useQuery({
    queryKey: ticketListKeys.picker(scope?.project ?? null, scope?.milestone ?? null, query?.kind ?? null, query?.q ?? null, limit),
    queryFn: async (): Promise<PickedTicket[]> => {
      const params = new URLSearchParams({ limit: String(limit) });
      if (scope) params.set("project", scope.project);
      if (scope?.milestone) params.set("milestone", scope.milestone);
      if (query) params.set("q", query.q);
      const [list, exact] = await Promise.all([api.get<TicketsResponse>(`${ticketsPath}?${params.toString()}`), query?.kind === "key" ? exactTicket(query.key, scope) : null]);
      return exact ? [exact, ...list.tickets] : list.tickets;
    },
    placeholderData: keepPreviousData,
    enabled: useAuthed() && (query !== null || scope !== undefined),
  });
}

/** The top bar's search: `shown` rows are listed (one more is asked, to know there are more); nothing is asked below `min` characters. */
export function useTopbarSearch(asked: string, min: number, shown: number) {
  const query = parseTicketQuery(asked, "");
  const long = asked.trim().length >= min;
  return useQuery({
    queryKey: ticketListKeys.topbarSearch(query?.kind ?? null, query?.q ?? null),
    queryFn: async (): Promise<PickedTicket[]> => {
      const params = new URLSearchParams({ limit: String(shown + 1), q: query?.q ?? "" });
      const [list, exact] = await Promise.all([api.get<TicketsResponse>(`${ticketsPath}?${params.toString()}`), query?.kind === "key" ? exactTicket(query.key) : null]);
      return exact ? [exact, ...list.tickets] : list.tickets;
    },
    placeholderData: keepPreviousData,
    retry: false,
    enabled: useAuthed() && query !== null && long,
  });
}

/** The tickets of one project in one status, for a sidebar dot's strips; asked only while `wanted` (the list is open and the count is not zero). */
export function useStatusStrips(slug: string, status: string, limit: number, wanted: boolean) {
  return useQuery({
    queryKey: ticketListKeys.sidebarStrips(slug, status),
    queryFn: () => api.get<TicketsResponse>(`${ticketsPath}?${new URLSearchParams({ project: slug, status, limit: String(limit) }).toString()}`),
    enabled: useAuthed() && wanted,
    retry: false,
  });
}
