/* CL-421 / CL-419: the first project lead made from the wizard's own click (desktop app, owner). `POST /api/desktop/lead/plan` is the card (nothing written: the fields as they will be written, the
   server's problems as FIXED WORDS and the digest the click carries); `POST /api/desktop/lead` is the click (ONE transaction on the server: the project, the lead's agent row, its lane and one start
   request; no key, nothing started). The page then reads the start's fixed answer through `useLeadStartRequest` (the existing `GET /api/agents/{lead}/start-request`). Hand-mirrored (camelCase JSON). */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

export const LEAD_PROBLEMS = ["name_taken", "slug_taken", "key_taken", "key_reserved", "files_authority", "no_host", "no_session"] as const;
export type LeadProblem = (typeof LEAD_PROBLEMS)[number];

export interface LeadFieldsBody {
  projectName: string; projectKey: string; projectSlug: string; projectType?: string | null; rootFolder?: string | null;
  leadName: string; kind: string; model: string; effort?: string | null; folder: string; session: string; where?: "split" | "tab" | "space"; accountId?: number | null;
  installDrafts?: boolean; // CL-437b: also install the type's draft rules (drafts, automations OFF); part of the card and of its digest
}
export interface LeadPlan { fields: LeadFieldsBody; problems: LeadProblem[]; digest: string; drafts?: string[] }
export interface LeadMade { projectSlug: string; projectKey: string; lead: string; request: { id: string; state: "open" | "claimed" | "answered"; answer: string | null }; drafts?: { created: string[]; skipped: { name: string; reason: string }[] } | null }

/** The card: read only. */
export function useLeadPlan() {
  return useMutation({ mutationFn: (body: LeadFieldsBody) => api.post<LeadPlan>("/api/desktop/lead/plan", body) });
}

/** The click, with the digest of the card that was shown (a moved plan = 409 `stale`, nothing was written). */
export function useCreateLead() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: LeadFieldsBody & { planDigest: string }) => api.post<LeadMade>("/api/desktop/lead", body),
    onSuccess: () => { for (const k of ["projects", "agents", "board"]) void qc.invalidateQueries({ queryKey: [k] }); },
  });
}
