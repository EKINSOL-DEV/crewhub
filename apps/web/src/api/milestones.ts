/* The milestones router's api module (CL-37): its paths, its keys and what its writes refresh. Keys: ["features", slug, "all"] (the
   project's feature flags, api/projects.ts), ["milestones", slug, archived], ["milestone-progress", slug], ["milestone", ref] with
   ["milestone", ref, "progress" | "tickets" | "burnup" | "handoff-preview" | "handoff-tickets"] under it, ["milestone-handoffs", id].
   The event stream invalidates them (state/events.tsx). Every write also refreshes what a milestone touches: the lists, the
   progress, the boards and the ticket pages. */
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { api, ApiError } from "./client";
import { ticketKeys, ticketListKeys, boardKeys, milestoneKeys } from "./keys";
import { useProjectFeature } from "./projects";
import { useAuthed } from "./session";
import { useSession } from "../state/session";
import type {
  AttachTicketsRequest, AttachTicketsResponse, BurnupResponse, CreateHeldTicketRequest, CreateMilestoneRequest, DetachTicketsRequest, DetachTicketsResponse,
  HandoffPreviewRequest, HandoffPreviewResponse, HandoffRequest, HandoffResponse, HandoffsResponse,
  MilestoneProgressResponse, MilestoneResponse, MilestonesProgressResponse, MilestonesResponse, MoveMilestoneRequest, PatchMilestoneRequest, PatchTicketRequest,
  MilestoneSummary, TicketResponse, TicketSummary, TicketsResponse,
} from "./types";

const enc = encodeURIComponent;

export const useMilestonesFeature = (slug: string) => useProjectFeature(slug, "milestones");
/** The ticket surfaces (M8) only need the answer: off until known. */
export const useMilestonesEnabled = (slug: string): boolean => useMilestonesFeature(slug).enabled;

/** Whether a milestone takes tickets: planned or active (the server's `require_open` refuses a done or cancelled one). */
export const takesTickets = (m: { state: string }) => m.state === "planned" || m.state === "active";

/** The milestones a ticket can be put in (pickers and filters): planned and active, by position, under the lists' prefix
    so a write refreshes them too. */
export function useMilestoneOptions(slug: string, enabled: boolean) {
  return useQuery({
    queryKey: milestoneKeys.options(slug),
    queryFn: async (): Promise<MilestoneSummary[]> => {
      const res = await api.get<MilestonesResponse>(`/api/projects/${enc(slug)}/milestones?limit=100&archived=0`);
      return res.milestones.filter(takesTickets);
    },
    staleTime: 30_000,
    enabled: useAuthed() && enabled && slug !== "",
  });
}

/** The words of a refused milestone write: each 409 code of the server has its own title and hint; any other 409 is the
    stale-version conflict. Returns `[title, hint]` i18n keys, or null when `e` is not a 409. */
export function conflictKeys(e: unknown): [string, string] | null {
  if (!(e instanceof ApiError) || e.status !== 409) return null;
  switch (e.code) {
    case "milestone_closed":
      return ["ticket.milestoneClosedTitle", "ticket.milestoneClosedHint"];
    case "milestone_archived":
      return ["ticket.milestoneArchivedTitle", "ticket.milestoneArchivedHint"];
    case "ticket_held":
      return ["ticket.heldTitle", "ticket.heldHint"];
    case "subtasks_open":
    case "parent_closed":
      return null; /* its own words: toastError */
    default:
      return ["ticket.conflictTitle", "ticket.conflictHint"];
  }
}

/** The milestones of a project by position, paged by cursor. Archived ones are their own list. */
export function useMilestones(slug: string, archived: boolean, enabled = true) {
  return useInfiniteQuery({
    queryKey: milestoneKeys.list(slug, archived),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      api.get<MilestonesResponse>(`/api/projects/${enc(slug)}/milestones?limit=50&archived=${archived ? 1 : 0}${pageParam ? `&cursor=${enc(pageParam)}` : ""}`),
    getNextPageParam: (last) => last.nextCursor,
    placeholderData: keepPreviousData,
    enabled: useAuthed() && enabled && slug !== "",
  });
}

/** The counts of every milestone of the project in one statement, by milestone id. */
export function useMilestonesProgress(slug: string, enabled = true) {
  return useQuery({
    queryKey: milestoneKeys.progress(slug),
    queryFn: () => api.get<MilestonesProgressResponse>(`/api/projects/${enc(slug)}/milestones/progress`),
    enabled: useAuthed() && enabled && slug !== "",
  });
}

export function useMilestone(ref: string, enabled = true) {
  return useQuery({
    queryKey: milestoneKeys.one(ref),
    queryFn: () => api.get<MilestoneResponse>(`/api/milestones/${enc(ref)}`),
    enabled: useAuthed() && enabled && ref !== "",
  });
}

export function useMilestoneProgress(ref: string, enabled = true) {
  return useQuery({
    queryKey: milestoneKeys.oneProgress(ref),
    queryFn: () => api.get<MilestoneProgressResponse>(`/api/milestones/${enc(ref)}/progress`),
    enabled: useAuthed() && enabled && ref !== "",
  });
}

/** The tickets of a milestone, newest update first, archived ones included (they are Done). */
export function useMilestoneTickets(ref: string, enabled = true) {
  return useInfiniteQuery({
    queryKey: milestoneKeys.tickets(ref),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => api.get<TicketsResponse>(`/api/milestones/${enc(ref)}/tickets?limit=100${pageParam ? `&cursor=${enc(pageParam)}` : ""}`),
    getNextPageParam: (last) => last.nextCursor,
    placeholderData: keepPreviousData,
    enabled: useAuthed() && enabled && ref !== "",
  });
}

/* A milestone write touches the lists and counts, the milestone pages, and (membership) the boards and tickets. The page is
   opened by key ("CL-M3") and written by id: the prefix ["milestone"] covers both spellings of its key. */
export function invalidateMilestones(qc: QueryClient, slug: string) {
  void qc.invalidateQueries({ queryKey: milestoneKeys.project(slug) });
  void qc.invalidateQueries({ queryKey: milestoneKeys.progress(slug) });
  void qc.invalidateQueries({ queryKey: milestoneKeys.all });
}

function invalidateMembership(qc: QueryClient, slug: string) {
  invalidateMilestones(qc, slug);
  void qc.invalidateQueries({ queryKey: boardKeys.project(slug) });
  void qc.invalidateQueries({ queryKey: ticketListKeys.all });
  void qc.invalidateQueries({ queryKey: ticketKeys.all });
}

/** What a change of a ticket's milestone or prepared state touches besides the ticket (the ticket page's PATCH). */
export function useRefreshMilestones(slug: string) {
  const qc = useQueryClient();
  return () => invalidateMembership(qc, slug);
}

/** Takes one ticket out of its milestone from the ticket page: the milestone's revision is read fresh, the detach carries
    the reason. */
export function useDetachTicket(ticketRef: string, slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { milestoneId: string; ticketId: string; version: number; reason: string }) => {
      const { milestone } = await api.get<MilestoneResponse>(`/api/milestones/${enc(v.milestoneId)}`);
      return api.post<DetachTicketsResponse>(`/api/milestones/${enc(v.milestoneId)}/detach`, {
        revision: milestone.revision,
        tickets: [{ id: v.ticketId, version: v.version }],
        reason: v.reason,
      } satisfies DetachTicketsRequest);
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ticketKeys.one(ticketRef) });
      invalidateMembership(qc, slug);
    },
  });
}

export function useCreateMilestone(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateMilestoneRequest) => api.post<MilestoneResponse>(`/api/projects/${enc(slug)}/milestones`, body),
    onSettled: () => invalidateMilestones(qc, slug),
  });
}

/** Edits and state changes of one milestone (title, date, owner, description, state), by revision. `ref` is the id or the key. */
export function usePatchMilestone(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ ref, ...body }: PatchMilestoneRequest & { ref: string }) => api.patch<MilestoneResponse>(`/api/milestones/${enc(ref)}`, body),
    onSettled: () => invalidateMilestones(qc, slug),
  });
}

export function useMoveMilestone(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ ref, ...body }: MoveMilestoneRequest & { ref: string }) => api.post<MilestoneResponse>(`/api/milestones/${enc(ref)}/move`, body),
    onSettled: () => invalidateMilestones(qc, slug),
  });
}

export function useArchiveMilestone(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ ref, restore, revision }: { ref: string; restore?: boolean; revision: number }) =>
      api.post<MilestoneResponse>(`/api/milestones/${enc(ref)}/${restore ? "restore" : "archive"}`, { revision }),
    onSettled: () => invalidateMilestones(qc, slug),
  });
}

export function useDeleteMilestone(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ ref, revision }: { ref: string; revision: number }) => api.del<void>(`/api/milestones/${enc(ref)}?revision=${revision}`),
    onSettled: () => invalidateMilestones(qc, slug),
  });
}

export function useAttachTickets(slug: string, ref: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: AttachTicketsRequest) => api.post<AttachTicketsResponse>(`/api/milestones/${enc(ref)}/attach`, body),
    onSettled: () => invalidateMembership(qc, slug),
  });
}

export function useDetachTickets(slug: string, ref: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: DetachTicketsRequest) => api.post<DetachTicketsResponse>(`/api/milestones/${enc(ref)}/detach`, body),
    onSettled: () => invalidateMembership(qc, slug),
  });
}

/** A ticket made in the milestone: held ("Prepared"), it wakes no agent until the hand-off. */
export function useCreateHeldTicket(slug: string, ref: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateHeldTicketRequest) => api.post<TicketResponse>(`/api/milestones/${enc(ref)}/tickets/new`, body),
    onSettled: () => invalidateMembership(qc, slug),
  });
}

/** Releases a prepared ticket: a person's action; the ticket is routed as a new ticket. */
export function useReleaseTicket(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ ticket, version }: { ticket: string; version: number }) =>
      api.patch<TicketResponse>(`/api/tickets/${enc(ticket)}`, { version, held: false } satisfies PatchTicketRequest),
    onSettled: () => invalidateMembership(qc, slug),
  });
}

/** The burn-up of a milestone, in its own query under the milestone's key: whatever refreshes the page (an event, a poll, a
    write) refreshes the chart. `null` = this server has no burn-up (404/405): nothing is shown. */
export function useBurnup(ref: string, enabled = true) {
  return useQuery({
    queryKey: milestoneKeys.burnup(ref),
    queryFn: async (): Promise<BurnupResponse | null> => {
      try {
        return await api.get<BurnupResponse>(`/api/milestones/${enc(ref)}/burnup`);
      } catch (e) {
        if (e instanceof ApiError && (e.status === 404 || e.status === 405)) return null;
        throw e;
      }
    },
    enabled: useAuthed() && enabled && ref !== "",
  });
}

/** The hand-offs of a milestone. The event stream refreshes `["milestone-handoffs", id]` on a milestone event and on
    every delivery of the project. */
export function useHandoffs(milestoneId: string, enabled = true) {
  return useInfiniteQuery({
    queryKey: milestoneKeys.handoffs(milestoneId),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => api.get<HandoffsResponse>(`/api/milestones/${enc(milestoneId)}/handoffs?limit=20${pageParam ? `&cursor=${enc(pageParam)}` : ""}`),
    getNextPageParam: (last) => last.nextCursor,
    placeholderData: keepPreviousData,
    enabled: useAuthed() && enabled && milestoneId !== "",
  });
}

export function useWithdrawHandoff(slug: string, milestoneId: string) {
  const qc = useQueryClient();
  const refresh = useRefreshMilestones(slug);
  return useMutation({
    mutationFn: ({ handoffId, revision }: { handoffId: string; revision: number }) =>
      api.post<HandoffResponse>(`/api/milestones/${enc(milestoneId)}/handoffs/${enc(handoffId)}/withdraw`, { revision }),
    onSettled: () => {
      refresh();
      void qc.invalidateQueries({ queryKey: milestoneKeys.handoffs(milestoneId) });
    },
  });
}

/** The preview, under the milestone's key: a ticket event, a poll or a write refreshes it while the dialog is open. Handing
    off is a person's: an agent's session asks for no preview (the server would answer 403). */
export function useHandoffPreview(milestoneId: string, recipientId: string | null, enabled: boolean) {
  const human = useSession().principal?.kind === "user";
  return useQuery({
    queryKey: milestoneKeys.handoffPreview(milestoneId, recipientId ?? ""),
    queryFn: () => api.post<HandoffPreviewResponse>(`/api/milestones/${enc(milestoneId)}/handoff/preview`, (recipientId ? { recipientId } : {}) satisfies HandoffPreviewRequest),
    staleTime: 0,
    gcTime: 0,
    enabled: useAuthed() && human && enabled,
  });
}

/** Every ticket of the milestone, page after page: the preview names a ticket by id and key, its title and its Prepared mark
    are here, also for the tickets beyond the first page of 100. */
export function useAllMilestoneTickets(milestoneId: string, enabled: boolean) {
  return useQuery({
    queryKey: milestoneKeys.handoffTickets(milestoneId),
    queryFn: async () => {
      const rows: TicketSummary[] = [];
      let cursor: string | null = null;
      do {
        const page: TicketsResponse = await api.get<TicketsResponse>(`/api/milestones/${enc(milestoneId)}/tickets?limit=100${cursor ? `&cursor=${enc(cursor)}` : ""}`);
        rows.push(...page.tickets);
        cursor = page.nextCursor;
      } while (cursor);
      return rows;
    },
    enabled: useAuthed() && enabled,
  });
}

export function useHandoff(slug: string, milestoneId: string) {
  const qc = useQueryClient();
  const refresh = useRefreshMilestones(slug);
  return useMutation({
    mutationFn: (body: HandoffRequest) => api.post<HandoffResponse>(`/api/milestones/${enc(milestoneId)}/handoff`, body),
    onSettled: () => {
      refresh();
      void qc.invalidateQueries({ queryKey: milestoneKeys.handoffs(milestoneId) });
    },
  });
}
