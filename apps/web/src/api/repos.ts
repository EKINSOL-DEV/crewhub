/* The repos routes' api module (`/api/projects/{slug}/repos`, `release-target`; the Repos card, CL-26 T46). Key: ["repos", slug, includeRetired]; a `repo.*` event refreshes ["repos"]
   (state/events.tsx). The release target is a fact of the project: choosing it, and retiring the repo that is it, move the
   project's revision, so those refresh ["projects"] too (the other cards save with that revision). */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError } from "./client";
import { projectKeys, repoKeys, projectExtraKeys } from "./keys";
import { isConflict } from "./errors";
import { useAuthed } from "./session";
import type { CreateRepoRequest, PatchRepoRequest, ReleaseTargetRequest, RepoResponse, ReposResponse } from "./types";

const enc = encodeURIComponent;
const base = (slug: string) => `/api/projects/${enc(slug)}`;
const retiredToo = (on: boolean) => (on ? "?includeRetired=1" : "");

export function useRepos(slug: string, includeRetired: boolean) {
  return useQuery({
    queryKey: repoKeys.list(slug, includeRetired),
    queryFn: () => api.get<ReposResponse>(`${base(slug)}/repos${retiredToo(includeRetired)}`),
    placeholderData: (previous, query) => (query?.queryKey[1] === slug ? keepPreviousData(previous) : undefined), // "Show retired" keeps the list on screen
    enabled: useAuthed() && slug !== "",
  });
}

/** A draft release of the project is tagged: its release target cannot move now. */
export const isTargetLocked = (e: unknown): boolean => e instanceof ApiError && e.code === "release_target_locked";

/** The repository or its branch is not what this page showed. */
export const isTargetChanged = (e: unknown): boolean => e instanceof ApiError && e.code === "target_changed";

/** Add, edit, retire and unretire the project's repos, and choose its release target. A write that was refused because
    something changed (a lost compare-and-swap, a locked target, a repo that exists) reloads the list. */
export function useRepoMutations(slug: string, includeRetired: boolean) {
  const qc = useQueryClient();
  const repos = () => void qc.invalidateQueries({ queryKey: repoKeys.project(slug) });
  const history = () => void qc.invalidateQueries({ queryKey: projectExtraKeys.history(slug) });
  const project = () => void qc.invalidateQueries({ queryKey: projectKeys.all });
  const changed = () => {
    repos();
    history();
    project(); // the repo count, and the target when the repo was it
  };
  const onError = (e: unknown) => {
    if (e instanceof ApiError && e.status === 409) {
      repos();
      if (isConflict(e)) project();
    }
  };
  const create = useMutation({ mutationFn: (body: CreateRepoRequest) => api.post<RepoResponse>(`${base(slug)}/repos`, body), onSuccess: changed, onError });
  const patch = useMutation({
    mutationFn: ({ id, ...body }: PatchRepoRequest & { id: string }) => api.patch<RepoResponse>(`${base(slug)}/repos/${enc(id)}`, body),
    onSuccess: changed,
    onError,
  });
  const retire = useMutation({
    mutationFn: ({ id, revision }: { id: string; revision: number }) => api.post<RepoResponse>(`${base(slug)}/repos/${enc(id)}/retire`, { revision }),
    onSuccess: changed,
    onError,
  });
  const unretire = useMutation({
    mutationFn: ({ id, revision }: { id: string; revision: number }) => api.post<RepoResponse>(`${base(slug)}/repos/${enc(id)}/unretire`, { revision }),
    onSuccess: changed,
    onError,
  });
  const target = useMutation({
    mutationFn: (body: ReleaseTargetRequest) => api.put<ReposResponse>(`${base(slug)}/release-target${retiredToo(includeRetired)}`, body),
    /* the answer is the list as it is now, with the project's new revision: a second choice right after sends that one */
    onSuccess: (res) => {
      qc.setQueryData(repoKeys.list(slug, includeRetired), res);
      changed();
    },
    onError,
  });
  return { create, patch, retire, unretire, target };
}
