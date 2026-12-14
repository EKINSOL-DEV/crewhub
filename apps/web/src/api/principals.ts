/* The principals router's api module (`/api/principals`): who can be named (assignees, authors, actors). ONE hook for every screen (CL-619): the board, the lists, the dialogs, the ticket page and the setup pages. */
import { useQuery } from "@tanstack/react-query";
import { api } from "./client";
import { miscKeys } from "./keys";
import { useAuthed } from "./session";
import type { PrincipalsResponse } from "./types";

export const principalsPath = "/api/principals";

export function usePrincipals() {
  return useQuery({ queryKey: miscKeys.principals, queryFn: () => api.get<PrincipalsResponse>(principalsPath), staleTime: 60_000, enabled: useAuthed() });
}
