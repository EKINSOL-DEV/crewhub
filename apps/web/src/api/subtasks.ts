/* The subtasks' api module (CL-111 S4; the tickets router asked by parent). The list sits under ["ticket", parentKey, "subtasks"], so the live-event invalidation of
   ["ticket", ref] (the parent gets a `ticket.updated` when a subtask is made, moved or assigned) refreshes it with the ticket. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { agentsPath } from "./agents";
import { api } from "./client";
import { ticketKeys, ticketListKeys, boardKeys, agentKeys, projectKeys, activityKeys } from "./keys";
import { usePrincipals } from "./principals";
import { useAuthed } from "./session";
import { ticketsPath } from "./tickets";
import type { AgentsDetailResponse, PrincipalRef, TicketResponse, TicketsResponse, TicketSummary } from "./types";
import { bySubNumber } from "../components/ticket/subtasks";

const enc = encodeURIComponent;
/* A ticket has at most 20 open subtasks (S2) and 999 in all; 200 is the API's page maximum. */
export const SUBTASK_LIMIT = 200;

export const subtasksKey = ticketKeys.subtasks;

export function useSubtasks(parentKey: string, enabled = true) {
  const authed = useAuthed();
  return useQuery({
    queryKey: subtasksKey(parentKey),
    queryFn: async (): Promise<TicketSummary[]> => {
      const res = await api.get<TicketsResponse>(`${ticketsPath}?parent=${enc(parentKey)}&limit=${SUBTASK_LIMIT}`);
      return bySubNumber(res.tickets);
    },
    enabled: authed && enabled,
  });
}

export function useCreateSubtask(parentKey: string, slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { title: string; assigneeId: string | null }) =>
      api.post<TicketResponse>(ticketsPath, { project: slug, title: v.title, kind: "task", parent: parentKey, assigneeId: v.assigneeId }),
    onSettled: () => {
      for (const key of [subtasksKey(parentKey), ticketKeys.one(parentKey), boardKeys.project(slug), ticketListKeys.all, projectKeys.all, activityKeys.all]) void qc.invalidateQueries({ queryKey: key });
    },
  });
}

/* Who a subtask can be given to (the server refuses the others with 403 `forbidden`, field assigneeId): the enabled people (the principals list
   leaves out disabled ones), and the agents that lead or are members of this project. Until the agents are read, only the people. */
export function useAssignable(slug: string): PrincipalRef[] {
  const authed = useAuthed();
  const principals = usePrincipals().data?.principals ?? [];
  const agents = useQuery({ queryKey: agentKeys.all, queryFn: () => api.get<AgentsDetailResponse>(agentsPath), enabled: authed, staleTime: 60_000 });
  const here = new Set(
    (agents.data?.agents ?? []).filter((a) => [...(a.projects?.lead ?? []), ...(a.projects?.member ?? [])].some((p) => p.slug === slug)).map((a) => a.id),
  );
  return principals.filter((p) => p.kind === "user" || (p.kind === "agent" && here.has(p.id)));
}
