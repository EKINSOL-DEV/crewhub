/* What the app itself reads of the automations: an agent's name for a list of rules, and the draft rules of a project type for the wizard. The Automations pages and their requests are the built-in plugin's
   (plugins/automations/web, CL-860). */
import { useQuery } from "@tanstack/react-query";
import { api } from "./client";
import { useAgentsDetailList } from "./agents";
import { automationKeys } from "./keys";
import { useAuthed } from "./session";
import type { TypeDraftsResponse } from "./types";

const enc = encodeURIComponent;

/* A lead's display name by id (the agents list is admin only; anybody else sees the id). */
export function useAgentNames(enabled: boolean): (id: string) => string {
  const q = useAgentsDetailList(enabled);
  return (id) => q.data?.agents.find((a) => a.id === id)?.displayName || id;
}

/** CL-437: the draft rules of a project type (names and why), for the wizard's "use the <type> rule template?"; none for no type. A type without drafts answers an empty list: no question. */
export function useTypeDrafts(type: string) {
  const found = useQuery({ queryKey: automationKeys.typeDrafts(type), queryFn: () => api.get<TypeDraftsResponse>(`/api/automations/drafts?type=${enc(type)}`), enabled: useAuthed() && type !== "", staleTime: 600_000, retry: false });
  return found.data?.drafts ?? NO_DRAFTS;
}
const NO_DRAFTS: TypeDraftsResponse["drafts"] = [];
