/* The project links of the Overview (CL-546; the api module of the projects router's links: its paths, key and reload live here only). Key: ["projects", "links", slug]: a `project.*` event refreshes ["projects"] (state/events.tsx),
   and the link changes are `project.updated` events, so a second tab and the project's lead agent show up without a reload. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { projectKeys } from "./keys";
import { useAuthed } from "./session";
import type { ProjectLinkResponse, ProjectLinksResponse } from "./types";

const enc = encodeURIComponent;
const base = (slug: string) => `/api/projects/${enc(slug)}/links`;

export function useProjectLinks(slug: string) {
  return useQuery({
    queryKey: projectKeys.links(slug),
    queryFn: () => api.get<ProjectLinksResponse>(base(slug)),
    enabled: useAuthed() && slug !== "",
  });
}

/** Add, edit and remove (the owner's session; the server refuses everyone else). Every outcome reloads the list. */
export function useLinkMutations(slug: string) {
  const qc = useQueryClient();
  const reload = () => void qc.invalidateQueries({ queryKey: projectKeys.links(slug) });
  const add = useMutation({ mutationFn: (body: { label: string; url: string }) => api.post<ProjectLinkResponse>(base(slug), body), onSettled: reload });
  const edit = useMutation({ mutationFn: ({ id, ...body }: { id: string; label?: string; url?: string }) => api.patch<ProjectLinkResponse>(`${base(slug)}/${enc(id)}`, body), onSettled: reload });
  const remove = useMutation({ mutationFn: (id: string) => api.del<void>(`${base(slug)}/${enc(id)}`), onSettled: reload });
  return { add, edit, remove };
}
