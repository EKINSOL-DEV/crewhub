/* CL-468: the installation's assistant (the agent the automation builder chats with), as the SERVER holds it: GET /api/assistant for anyone signed in, PUT for the owner.
   The web never names the partner itself. `assistant: null` = there is none (nothing set and no usable Inbox lead, or the setting points at an agent that is gone or off). */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, shouldRetry } from "./client";
import type { AssistantResponse } from "./types";

/** AssistantOut and AssistantResponse are generated from the contract (CL-610.2). What anyone signed in gets: `id` and `displayName`. `source` and `stored` come to an admin only (the Settings card); a member never sees them. */
export type { AssistantOut, AssistantResponse } from "./types";

export const assistantQueryKey = ["assistant"] as const;

export function useAssistant() {
  return useQuery({ queryKey: assistantQueryKey, retry: shouldRetry, queryFn: () => api.get<AssistantResponse>("/api/assistant") });
}

/** The owner chooses the assistant (an agent id) or clears the choice (null: back to the Inbox lead). */
export function usePutAssistant() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (agentId: string | null) => api.put<AssistantResponse>("/api/assistant", { agentId }),
    onSuccess: (saved) => { qc.setQueryData(assistantQueryKey, saved); },
    onError: () => { void qc.invalidateQueries({ queryKey: assistantQueryKey }); },
  });
}
