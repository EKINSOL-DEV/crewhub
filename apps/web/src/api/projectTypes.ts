/* The project-types router's api module (CL-294, CL-377 S2): the closed list the pickers read, the type editor and its import/export. Keys: ["project-types"]
   (the pickers' list), ["project-types", "all", admin] (admins: archived made types too), ["project-types", "skills"], ["project-types", "export", id].
   Every write refreshes ["project-types"] (the list, the New project wizard) and the template lists. Writers: owners and admins (the server enforces it). */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { projectTypeKeys, templateKeys } from "./keys";
import { useAuthed } from "./session";
import type { CreateProjectTypeRequest, ImportApplyIn, ImportPlanOut, ImportResultOut, ProjectTypeOut, ProjectTypesFile, ProjectTypeResponse, ProjectTypesResponse, SkillOut, SkillsResponse, UpdateProjectTypeRequest } from "./types";

const enc = encodeURIComponent;

const NO_TYPES: ProjectTypeOut[] = [];

/** The closed list of project types (CL-294, GET /api/project-types). An older server (404), an error or an empty list all come back as NO types, and
    then no select is shown anywhere. Label and explainer are the server's own text: they are shown as plain text, never as HTML or markdown. */
export function useProjectTypes(): ProjectTypeOut[] {
  const found = useQuery({ queryKey: projectTypeKeys.all, queryFn: () => api.get<ProjectTypesResponse>("/api/project-types"), enabled: useAuthed(), staleTime: 600_000, retry: false });
  return found.data?.types ?? NO_TYPES;
}

/** Every type, built in and made; an admin also gets the archived made ones. */
export function useAllTypes(admin: boolean) {
  return useQuery({
    queryKey: projectTypeKeys.admin(admin),
    queryFn: async (): Promise<ProjectTypeOut[]> => (await api.get<ProjectTypesResponse>(`/api/project-types${admin ? "?archived=1" : ""}`)).types,
    enabled: useAuthed(),
  });
}

/** The reviewed skills a made type may name. */
export function useTypeSkills() {
  return useQuery({
    queryKey: projectTypeKeys.skills,
    queryFn: async (): Promise<SkillOut[]> => (await api.get<SkillsResponse>("/api/project-types/skills")).skills,
    enabled: useAuthed(),
    staleTime: 600_000,
  });
}

function useRefreshing() {
  const qc = useQueryClient();
  return () => {
    void qc.invalidateQueries({ queryKey: projectTypeKeys.all });
    void qc.invalidateQueries({ queryKey: templateKeys.all });
  };
}

export function useCreateType() {
  const refresh = useRefreshing();
  return useMutation({ mutationFn: (body: CreateProjectTypeRequest) => api.post<ProjectTypeResponse>("/api/project-types", body), onSuccess: refresh });
}

export function useUpdateType(id: string) {
  const refresh = useRefreshing();
  return useMutation({ mutationFn: (body: UpdateProjectTypeRequest) => api.put<ProjectTypeResponse>(`/api/project-types/${enc(id)}`, body), onSuccess: refresh });
}

export function useArchiveType() {
  const refresh = useRefreshing();
  return useMutation({ mutationFn: (id: string) => api.del<ProjectTypeResponse>(`/api/project-types/${enc(id)}`), onSuccess: refresh });
}

export function useRestoreType() {
  const refresh = useRefreshing();
  return useMutation({ mutationFn: (id: string) => api.post<ProjectTypeResponse>(`/api/project-types/${enc(id)}/restore`, {}), onSuccess: refresh });
}

/** The file a type exports to, read once when the Export dialog opens: what the dialog lists is exactly what is saved. */
export function useExportFile(id: string, enabled: boolean) {
  return useQuery({
    queryKey: projectTypeKeys.export(id),
    queryFn: (): Promise<ProjectTypesFile> => api.get<ProjectTypesFile>(`/api/project-types/${enc(id)}/export`),
    enabled: useAuthed() && enabled,
    staleTime: 0,
    gcTime: 0,
  });
}

/** CL-377 S4: the preview writes nothing; the apply refreshes the type and template lists. */
export function useImportPreview() {
  return useMutation({ mutationFn: (file: unknown) => api.post<ImportPlanOut>("/api/project-types/import/preview", file) });
}

export function useImportApply() {
  const refresh = useRefreshing();
  return useMutation({ mutationFn: (body: ImportApplyIn) => api.post<ImportResultOut>("/api/project-types/import", body), onSuccess: refresh });
}
