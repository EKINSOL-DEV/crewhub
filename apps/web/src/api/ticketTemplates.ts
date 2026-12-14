/* The ticket-templates router's api module (CL-293, CL-369): the named templates, their editor in Settings → Projects → Templates and Types, and the
   assignment of templates to a project type. Keys: ["ticket-templates"] (the editor's Templates menu), ["ticket-templates", "list", archived],
   ["ticket-templates", "one", name], ["ticket-templates", "resolved", slug, kind]. A save refreshes ["ticket-templates"] and ["project-types"].
   Read: any signed-in person; write: owner and admins (the server enforces it). */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, retryOnce } from "./client";
import { templateKeys, projectTypeKeys } from "./keys";
import { useAuthed } from "./session";
import type {
  ApiErrorCode, CreateTemplateRequest, ProjectTypeResponse, PutTemplateRequest, ResolvedTemplateResponse, PutTypeTemplatesRequest, StartersResponse, TemplateResponse, TicketTemplatesResponse,
} from "./types";

const enc = encodeURIComponent;

export const useTicketTemplates = () =>
  useQuery({ queryKey: templateKeys.all, queryFn: () => api.get<TicketTemplatesResponse>("/api/ticket-templates"), enabled: useAuthed(), staleTime: 600_000 });

/** The templates; archived ones too when asked. */
export function useTemplateList(archived: boolean) {
  return useQuery({
    queryKey: templateKeys.list(archived),
    queryFn: () => api.get<TicketTemplatesResponse>(`/api/ticket-templates${archived ? "?archived=1" : ""}`),
    enabled: useAuthed(),
  });
}

/** The template this project assigns to a new ticket of `kind` (route 10); `null` data = none, an older server (404) = none too, so the caller falls back to the type's own. */
export function useResolvedTemplate(slug: string, kind: string) {
  return useQuery({
    queryKey: templateKeys.resolved(slug, kind),
    queryFn: () => api.get<ResolvedTemplateResponse>(`/api/projects/${enc(slug)}/ticket-template?kind=${enc(kind)}`),
    enabled: useAuthed() && slug !== "",
    retry: false,
    staleTime: 60_000,
  });
}

/** One template with its body, hints and revisions. */
export function useTemplate(name: string) {
  return useQuery({
    queryKey: templateKeys.one(name),
    queryFn: () => api.get<TemplateResponse>(`/api/ticket-templates/${enc(name)}`),
    enabled: useAuthed() && name !== "",
    retry: retryOnce,
  });
}

function useRefreshing() {
  const qc = useQueryClient();
  return () => {
    void qc.invalidateQueries({ queryKey: templateKeys.all });
    void qc.invalidateQueries({ queryKey: projectTypeKeys.all });
  };
}

export function useCreateTemplate() {
  const refresh = useRefreshing();
  return useMutation({ mutationFn: (body: CreateTemplateRequest) => api.post<TemplateResponse>("/api/ticket-templates", body), onSuccess: refresh });
}

export function useSaveTemplate(name: string) {
  const refresh = useRefreshing();
  return useMutation({ mutationFn: (body: PutTemplateRequest) => api.put<TemplateResponse>(`/api/ticket-templates/${enc(name)}`, body), onSuccess: refresh });
}

export function useArchiveTemplate(name: string) {
  const refresh = useRefreshing();
  return useMutation({ mutationFn: () => api.del<TemplateResponse>(`/api/ticket-templates/${enc(name)}`), onSuccess: refresh });
}

export function useRestoreTemplate(name: string) {
  const refresh = useRefreshing();
  return useMutation({ mutationFn: () => api.post<TemplateResponse>(`/api/ticket-templates/${enc(name)}/restore`, {}), onSuccess: refresh });
}

export function useAddStarters() {
  const refresh = useRefreshing();
  return useMutation({ mutationFn: () => api.post<StartersResponse>("/api/ticket-templates/starters", {}), onSuccess: refresh });
}

/** Assigns templates to a project type (the path is the project-types router's; the save belongs to the templates editor). */
export function useSetTypeTemplates(typeId: string) {
  const refresh = useRefreshing();
  return useMutation({
    mutationFn: (body: PutTypeTemplatesRequest) => api.put<ProjectTypeResponse>(`/api/project-types/${enc(typeId)}/templates`, body),
    onSuccess: refresh,
  });
}

export const isCode = (e: unknown, code: ApiErrorCode): boolean => e instanceof ApiError && String(e.code) === code;

/** The type ids a `template_assigned` refusal names (detail `{types: [ids]}`); none when the detail is anything else. */
export function assignedTypes(e: unknown): string[] {
  const types = e instanceof ApiError && e.detail && typeof e.detail === "object" ? (e.detail as { types?: unknown }).types : null;
  return Array.isArray(types) ? types.filter((x): x is string => typeof x === "string") : [];
}
