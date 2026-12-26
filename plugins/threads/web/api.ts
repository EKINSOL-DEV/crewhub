/* The threads router's api module (CL-969): its paths, its keys and what its writes refresh. Keys: ["threads", "list", slug] and ["threads", "one", id]; the live event of a message refreshes them all. */
import {
  ApiError, retryOnce, threadKeys, type OpenThreadRequest, type ReadThreadRequest, type ThreadMessagesResponse, type ThreadResponse, type ThreadsResponse, type WriteThreadRequest,
  useAuthed, useCore, useInfiniteQuery, useMutation, useQueryClient,
} from "@crewhub/plugin-sdk/pages";

const enc = encodeURIComponent;
const AT_ONCE = 50;

export const isOff = (e: unknown): boolean => e instanceof ApiError && e.code === "feature_off";
export const isMissing = (e: unknown): boolean => e instanceof ApiError && e.status === 404;

export function useThreads(slug: string) {
  const core = useCore();
  return useInfiniteQuery({
    queryKey: threadKeys.list(slug),
    queryFn: ({ pageParam }) => core.get<ThreadsResponse>(`/api/threads?project=${enc(slug)}${pageParam ? `&cursor=${enc(pageParam)}` : ""}`),
    initialPageParam: "",
    getNextPageParam: (page) => page.nextCursor ?? undefined,
    enabled: useAuthed() && slug !== "",
    retry: retryOnce,
  });
}

/** The last messages, and before them what "Show earlier messages" asks: the numbers have no gaps, so a page is the 50 before the first one that is here. */
export function useThread(id: string) {
  const core = useCore();
  return useInfiniteQuery({
    queryKey: threadKeys.one(id),
    queryFn: ({ pageParam }) => core.get<ThreadMessagesResponse>(`/api/threads/${enc(id)}?${pageParam ? `after=${pageParam.after}&` : ""}limit=${pageParam ? pageParam.limit : AT_ONCE}`),
    initialPageParam: null as { after: number; limit: number } | null,
    getNextPageParam: (page) => {
      const first = page.messages[0]?.number ?? 1;
      const after = Math.max(0, first - 1 - AT_ONCE);
      return first > 1 ? { after, limit: first - 1 - after } : undefined;
    },
    enabled: useAuthed() && id !== "",
    retry: retryOnce,
  });
}

function useReload() {
  const qc = useQueryClient();
  return () => void qc.invalidateQueries({ queryKey: threadKeys.all });
}

export function useOpenThread(slug: string) {
  const core = useCore();
  return useMutation({ mutationFn: (body: OpenThreadRequest) => core.post<ThreadResponse>(`/api/projects/${enc(slug)}/threads`, body), onSuccess: useReload() });
}

export function useWriteThread(id: string) {
  const core = useCore();
  return useMutation({ mutationFn: (body: WriteThreadRequest) => core.post<ThreadResponse>(`/api/threads/${enc(id)}/messages`, body), onSuccess: useReload() });
}

export function useMarkRead(id: string) {
  const core = useCore();
  return useMutation({ mutationFn: (body: ReadThreadRequest) => core.post<void>(`/api/threads/${enc(id)}/read`, body), onSuccess: useReload() });
}
