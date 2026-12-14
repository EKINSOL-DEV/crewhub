/* The rules api module (CL-115; project rules and a ticket's rules). Keys: ["rules", slug] (the project's values), ["ticket-rules", key] (a ticket's effective rules).
   An older server answers 404 or 405: the cards then say "not available" and show no made-up rows. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, retryOnce } from "./client";
import { ticketKeys, boardKeys, ruleKeys } from "./keys";
import { useAuthed } from "./session";
import type { PutRulesRequest, PutTicketRulesRequest, RuleOut, RulesResponse, TicketRulesResponse } from "./types";

const enc = encodeURIComponent;
export type ProjectRules = { available: true; rules: RuleOut[] } | { available: false; rules: RuleOut[] };

export function useProjectRules(slug: string) {
  return useQuery({
    queryKey: ruleKeys.project(slug),
    queryFn: async (): Promise<ProjectRules> => {
      try {
        return { available: true, rules: (await api.get<RulesResponse>(`/api/projects/${enc(slug)}/rules`)).rules };
      } catch (e) {
        if (e instanceof ApiError && (e.status === 404 || e.status === 405)) return { available: false, rules: [] };
        throw e;
      }
    },
    enabled: useAuthed() && slug !== "",
    retry: retryOnce,
  });
}

export function usePutRules(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: PutRulesRequest) => api.put<RulesResponse>(`/api/projects/${enc(slug)}/rules`, body),
    onSuccess: (res) => {
      qc.setQueryData(ruleKeys.project(slug), { available: true, rules: res.rules });
      void qc.invalidateQueries({ queryKey: ruleKeys.ticketAll }); // a ticket's effective rules follow the project's
    },
    onError: () => void qc.invalidateQueries({ queryKey: ruleKeys.project(slug) }),
  });
}

/* A ticket's effective rules (the project's values with its overrides on top): only asked for a ticket that has overrides. */
export function useTicketRules(key: string, enabled: boolean) {
  return useQuery({
    queryKey: ruleKeys.ticket(key),
    queryFn: () => api.get<TicketRulesResponse>(`/api/tickets/${enc(key)}/rules`),
    enabled: useAuthed() && enabled && key !== "",
    retry: retryOnce,
  });
}

export function usePutTicketRules(key: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: PutTicketRulesRequest) => api.put<TicketRulesResponse>(`/api/tickets/${enc(key)}/rules`, body),
    onSuccess: (res) => {
      qc.setQueryData(ruleKeys.ticket(key), res);
      void qc.invalidateQueries({ queryKey: ticketKeys.one(key) }); // the chip on the page and the marker on the cards
      void qc.invalidateQueries({ queryKey: boardKeys.all });
    },
    onError: () => void qc.invalidateQueries({ queryKey: ruleKeys.ticket(key) }),
  });
}
