/* The projects router's api module (Settings → Projects, the Archived page): its paths, its keys and what its writes refresh.
   Keys: ["projects", "admin", archived] (the list), ["projects", "one", slug] (a project), ["projects", "start", slug] (the clone);
   all sit under ["projects"], so the event stream and every save refresh them with the shell's list. Own keys: ["lead-impact", ...],
   projectExtraKeys.history(slug), featureKeys.project(slug) = ["features", slug] (the project's flags: ONE entry for the Features card, the Releases
   tab and the milestones and deploy pages, each with its own `select`). */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, ApiError, retryOnce } from "./client";
import { isConflict } from "./errors";
import { keys, projectKeys, projectExtraKeys, featureKeys, onboardingKey } from "./keys";
import { pluginKeys } from "./plugins";
import { useAuthed } from "./session";
import { useSession } from "../state/session";
import type {
  ArchiveProjectRequest, CreateProjectRequest, FeatureOut, ProjectFoldersResponse, FeaturesResponse, KeyCheckResponse, LeadImpactResponse, PatchProjectRequest, ProjectResponse, ProjectsResponse,
  ProjectHistoryResponse, ProjectStartResponse, PutFeatureRequest, ReorderProjectsRequest, ReorderProjectsResponse,
} from "./types";

const enc = encodeURIComponent;

/** `/api/projects/{slug}` and what hangs under it (`archive`, `restore`, `folders`, ...). */
export const projectPartPath = (slug: string, part: string) => `/api/projects/${enc(slug)}/${part}`;

/** The key family under ["projects"]: `all` is what every project event and save refreshes. */
export { projectKeys };

/** Every project, archived ones too when asked (admin only). */
export function useAdminProjects(archived: boolean) {
  const { isAdmin } = useSession();
  return useQuery({
    queryKey: projectKeys.admin(archived),
    queryFn: () => api.get<ProjectsResponse>(`/api/projects${archived ? "?includeArchived=1" : ""}`),
    enabled: useAuthed() && isAdmin,
  });
}

/** One project (an archived one resolves too). `enabled` lets a caller wait for its own condition (the Archived page asks only when the list lacks the project). */
export function useProject(slug: string, enabled = true) {
  return useQuery({
    queryKey: projectKeys.one(slug),
    queryFn: () => api.get<ProjectResponse>(`/api/projects/${enc(slug)}`),
    enabled: useAuthed() && enabled && slug !== "",
    retry: retryOnce,
  });
}

/** CL-500: the repo a project starts from and how its clone went (`start: null` = a project made without one). It sits under ["projects"], so every save and the event stream refresh it; the clone is made on a computer
    and reported by a command on that computer, so it is also read again when the person comes back to the page. */
export function useProjectStart(slug: string) {
  return useQuery({
    queryKey: projectKeys.start(slug),
    queryFn: () => api.get<ProjectStartResponse>(`/api/projects/${enc(slug)}/start`),
    enabled: useAuthed() && slug !== "",
    retry: false,
    refetchInterval: (q) => (q.state.data?.start?.clone === "waiting" ? 3000 : false), // CL-529: while the computer works on it
  });
}

/** CL-529: the owner's "Clone now" click: the server queues the clone for the computer that holds the folder (no body). */
export function useCloneNow(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<ProjectStartResponse>(`/api/projects/${enc(slug)}/start/clone`, {}),
    onSettled: () => void qc.invalidateQueries({ queryKey: projectKeys.start(slug) }),
  });
}

export function useCreateProject() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateProjectRequest) => api.post<ProjectResponse>("/api/projects", body),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: projectKeys.all });
      void qc.invalidateQueries({ queryKey: onboardingKey }); // Returning immediately must not reuse "no_project".
    },
  });
}

export function usePatchProject(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: PatchProjectRequest) => api.patch<ProjectResponse>(`/api/projects/${enc(slug)}`, body),
    onSuccess: (res) => {
      qc.setQueryData(projectKeys.one(slug), res);
      void qc.invalidateQueries({ queryKey: projectKeys.all });
      void qc.invalidateQueries({ queryKey: projectExtraKeys.history(slug) }); // my own save is a row of the History (its own key, no longer under ["projects"])
      void qc.invalidateQueries({ queryKey: projectExtraKeys.folders(slug) }); // new folders: the machine's check of the old ones is void
    },
    onError: (e) => {
      if (isConflict(e)) void qc.invalidateQueries({ queryKey: projectKeys.all });
    },
  });
}

export function useReorderProjects() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: ReorderProjectsRequest) => api.put<ReorderProjectsResponse>("/api/projects/order", body),
    /* The answer carries the new order and its revision: write both into the lists at once, so a second click before the
       refetch lands sends the right revision (no false 409). Archived rows stay where they were, after the active ones. */
    onSuccess: (res) => {
      qc.setQueriesData<ProjectsResponse>({ queryKey: projectKeys.adminAll }, (old) =>
        old ? { ...old, projects: [...res.projects, ...old.projects.filter((p) => p.archivedAt !== null)], orderRevision: res.orderRevision } : old,
      );
      qc.setQueryData<ProjectsResponse>(projectKeys.all, (old) => (old ? { ...old, projects: res.projects, orderRevision: res.orderRevision } : old));
    },
    onSettled: () => void qc.invalidateQueries({ queryKey: projectKeys.all }),
  });
}

/** `key`, debounced, checked on the server while the admin types: format, reserved (Linear), taken. Nothing is asked for an empty key. */
export function useKeyCheck(key: string, skip = false) {
  const [settled, setSettled] = useState(key);
  useEffect(() => {
    const h = setTimeout(() => setSettled(key), 250);
    return () => clearTimeout(h);
  }, [key]);
  const q = useQuery({
    queryKey: projectExtraKeys.keyCheck(settled),
    queryFn: () => api.get<KeyCheckResponse>(`/api/projects/key-check?key=${enc(settled)}`),
    enabled: useAuthed() && !skip && settled !== "",
    staleTime: 5_000,
  });
  return { result: settled === key ? q.data : undefined, pending: key !== "" && !skip && (settled !== key || q.isFetching) };
}

/** What a lead change would meet (nothing existing changes); asked only for a different, chosen lead. */
export function useLeadImpact(slug: string, leadId: string, enabled: boolean) {
  return useQuery({
    queryKey: projectExtraKeys.leadImpact(slug, leadId),
    queryFn: () => api.get<LeadImpactResponse>(`/api/projects/${enc(slug)}/lead-impact?leadId=${enc(leadId)}`),
    enabled: useAuthed() && enabled && leadId !== "",
    staleTime: 0,
  });
}

/** The project's audit events (project, repo and label changes), newest first, paged by cursor. Its own key, refreshed only by
    project, repo and label events (state/events.tsx), never by ticket events. */
export function useProjectHistory(slug: string, limit = 20) {
  return useInfiniteQuery({
    queryKey: projectExtraKeys.history(slug),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      api.get<ProjectHistoryResponse>(`/api/projects/${enc(slug)}/history?limit=${limit}${pageParam ? `&cursor=${enc(pageParam)}` : ""}`),
    getNextPageParam: (last) => last.nextCursor,
    enabled: useAuthed() && slug !== "",
  });
}

/** The project's feature flags, `GET /api/projects/{slug}/features`: ONE entry per project (CL-619), shared by the Features card, the Releases tab and the milestones and deploy pages; each reads it through its own
    `select` and keeps its own `enabled` and `staleTime`. A missing endpoint (404/405) is "not deployed yet" (`available: false`), never invented data; any other failure throws. */
export const projectFeaturesQuery = (slug: string) => ({
  queryKey: featureKeys.project(slug),
  queryFn: async () => {
    try {
      return { available: true as const, body: await api.get<FeaturesResponse>(`/api/projects/${enc(slug)}/features`) };
    } catch (e) {
      if (e instanceof ApiError && (e.status === 404 || e.status === 405)) return { available: false as const, body: null };
      throw e;
    }
  },
});

export function useFeaturesAdmin(slug: string) {
  return useQuery({
    ...projectFeaturesQuery(slug),
    select: (r) => (r.available ? { available: true as const, features: r.body.features } : { available: false as const, features: [] }),
    enabled: useAuthed() && slug !== "",
  });
}

export function usePutFeature(slug: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: PutFeatureRequest) => api.put<FeaturesResponse>(`/api/projects/${enc(slug)}/features`, body),
    onSuccess: (res) => {
      qc.setQueryData(featureKeys.project(slug), { available: true, body: res }); // the one entry: the card, the Releases tab and the pages read it through their own select
      void qc.invalidateQueries({ queryKey: featureKeys.capacity }); // a project's agent limit shows in the capacity numbers
    },
    onError: (e) => {
      if (isConflict(e)) void qc.invalidateQueries({ queryKey: featureKeys.project(slug) });
    },
  });
}

/** Whether a feature is on for the project, read from `GET /api/projects/{slug}/features` (`features` is a list of
    `{key, value}`). `null` = not in the answer; an answer in any other shape reads as "not in the answer" too. */
export function readFeature(features: unknown, key: string): boolean | null {
  if (!Array.isArray(features)) return null;
  const entry = (features as Partial<Pick<FeatureOut, "key" | "value">>[]).find((f) => f?.key === key);
  return typeof entry?.value === "boolean" ? entry.value : null;
}

/** Whether one feature of the project is on (the shared entry, read through a `select`). `ready` is false until the answer is known. A missing endpoint reads as off; any other failure is `failed` and never
    reads as "off": the pages show a load error instead of NotFound. */
export function useProjectFeature(slug: string, key: string): { enabled: boolean; ready: boolean; failed: boolean } {
  const q = useQuery({
    ...projectFeaturesQuery(slug),
    select: (r) => (r.available ? r.body.features : []),
    staleTime: 60_000,
    enabled: useAuthed() && slug !== "",
  });
  return { enabled: readFeature(q.data, key) === true, ready: q.isSuccess, failed: q.isError };
}

/** Asks for a project's features again (the "Try again" of a page that could not read them). */
export function useRetryProjectFeatures(slug: string): () => void {
  const qc = useQueryClient();
  return () => void qc.invalidateQueries({ queryKey: featureKeys.project(slug) });
}

export function useProjects(enabled = true) {
  return useQuery({ queryKey: keys.projects, queryFn: () => api.get<ProjectsResponse>("/api/projects"), enabled });
}

/** The machine's check of a project's folders (CL-43 O7): human admins and admin-scope leads (a member is 403, so only an admin asks).
    `projectExtraKeys.folders(slug)`: refreshed by `host.reported` and every `project.*` event (state/events.tsx). */
export function useProjectFolders(slug: string) {
  const { isAdmin } = useSession();
  return useQuery({
    queryKey: projectExtraKeys.folders(slug),
    queryFn: () => api.get<ProjectFoldersResponse>(projectPartPath(slug, "folders")),
    enabled: useAuthed() && isAdmin && slug !== "",
    retry: false,
    staleTime: 10_000,
  });
}

/** Archive or restore. The answer is the project as it is now: it goes into the cache at once, and every list that shows or
    hides the project (the sidebar, the boards, Settings) is refetched. A lost compare-and-swap reloads the project. */
export function useArchiveProject(slug: string, action: "archive" | "restore") {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: ArchiveProjectRequest) => api.post<ProjectResponse>(projectPartPath(slug, action), body),
    onSuccess: (res) => {
      qc.setQueryData(projectKeys.one(slug), res);
      void qc.invalidateQueries({ queryKey: projectKeys.all });
      void qc.invalidateQueries({ queryKey: pluginKeys.all, exact: true });
      void qc.invalidateQueries({ queryKey: projectExtraKeys.history(slug) });
    },
    onError: (e) => {
      if (isConflict(e)) void qc.invalidateQueries({ queryKey: projectKeys.all });
    },
  });
}
