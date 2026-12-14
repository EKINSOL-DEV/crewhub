/* The lead starts' api module: the owner's start request for a lead that is gone (CL-268 piece 5): POST asks, GET reads the newest request of that lead and its ONE fixed-word answer.
   The machine's `crewhub host watch` answers; the server's routes are `routers/lead_starts.py`. Bodies are not in types.ts (not a mirrored contract module). */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { agentStartRequestPath } from "./agents";
import { api, shouldRetry } from "./client";
import { useAuthed } from "./session";
import type { LeadStartAnswer } from "./types";

export type LeadStartAnswerWord = LeadStartAnswer | "expired"; // the server's 14 words (contracts/lead_starts.py) and the one it adds itself
export interface LeadStartRequest {
  id: string;
  agent: string;
  state: "open" | "claimed" | "answered";
  requestedAt: string;
  answeredAt: string | null;
  answer: LeadStartAnswerWord | null;
  held?: "clone" | null; // CL-530 part 2: waiting for the project's repo to be cloned (neither claimed nor expired meanwhile)
}
interface LeadStartResponse { request: LeadStartRequest | null }

export const leadStartKey = (name: string) => ["lead-start", name] as const;
const path = (name: string) => agentStartRequestPath(name);

/** An asked start is polled every 5 s until the machine answers; an answered or absent one is not. */
export function useLeadStartRequest(name: string) {
  return useQuery({
    queryKey: leadStartKey(name),
    queryFn: async () => (await api.get<LeadStartResponse>(path(name))).request,
    enabled: useAuthed() && name !== "",
    retry: shouldRetry,
    refetchInterval: (query) => (query.state.data && query.state.data.state !== "answered" ? 5000 : false),
  });
}

/** The owner asks (CL-477: the route is owner-only); an open request is returned, never doubled. */
export function useAskLeadStart(name: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async () => (await api.post<LeadStartResponse>(path(name))).request,
    onSuccess: (request) => qc.setQueryData(leadStartKey(name), request),
  });
}

/** CL-477: the ONE road to asking for a start. `request()` only opens the owner's confirmation; the POST goes out from `confirm()`, so no caller starts a lead without the owner's Yes. */
export function useConfirmedLeadStart(name: string) {
  const ask = useAskLeadStart(name);
  const [confirming, setConfirming] = useState(false);
  return {
    isPending: ask.isPending,
    confirming,
    request: () => setConfirming(true),
    cancel: () => setConfirming(false),
    confirm: (options?: Parameters<typeof ask.mutate>[1]) => { setConfirming(false); ask.mutate(undefined, options); },
  };
}
