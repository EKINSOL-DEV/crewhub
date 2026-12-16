/* CL-530 part 2: a NEW lead and its project made from the web on a SERVER install: the desktop's plan card and one-transaction click, with the computer that holds the project's folder (and
   runs its lead) and an optional repo. `POST /api/leads/plan` is the card (nothing written: the fields as they will be written, the server's problems as FIXED WORDS and the digest the click
   carries); `POST /api/leads` is the click (ONE transaction on the server: the project bound to the computer, the lead's agent row, its lane and one start request; no key, nothing started).
   Hand-mirrored (camelCase JSON, services/api/.../contracts/leads.py). */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, shouldRetry } from "./client";
import { claudeKeys, onboardingKey } from "./keys";
import type { LeadMade, LeadProblem } from "./desktopLead";
import type { ClaudeAccountsResponse } from "./types";
import { useAuthed } from "./session";

export interface ServerLeadBody {
  projectName: string; projectKey: string; projectSlug: string; projectType?: string | null; rootFolder: string;
  leadName: string; kind: "claude"; model: string; effort?: string | null; folder: string; session: string; where: "space"; accountId: number;
  startFrom?: { repo: string; branch?: string | null } | null; installDrafts?: boolean;
}
export interface ServerLeadPlan { fields: ServerLeadBody; problems: LeadProblem[]; digest: string; drafts?: string[] }

/** The card: read only. */
export function useServerLeadPlan() {
  return useMutation({ mutationFn: (body: ServerLeadBody) => api.post<ServerLeadPlan>("/api/leads/plan", body) });
}

/** The click, with the digest of the card that was shown (a moved plan = 409 `stale`, nothing was written). */
export function useCreateServerLead() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: ServerLeadBody & { planDigest: string }) => api.post<LeadMade>("/api/leads", body),
    onSuccess: () => {
      for (const k of ["projects", "agents", "board"]) void qc.invalidateQueries({ queryKey: [k] });
      void qc.invalidateQueries({ queryKey: onboardingKey });
    },
  });
}

/** The Claude accounts to choose from (account 1 = the standard one). */
export function useClaudeAccounts(enabled: boolean) {
  return useQuery({ queryKey: claudeKeys.accounts, queryFn: async () => (await api.get<ClaudeAccountsResponse>("/api/claude-accounts")).accounts, enabled: useAuthed() && enabled, retry: shouldRetry, staleTime: 60_000 });
}
