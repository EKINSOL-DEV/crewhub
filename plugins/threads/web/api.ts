/* The threads router's api module (CL-969): its paths, its keys and what its writes refresh. Keys: ["threads", "list", slug] and ["threads", "one", id]; the live event of a message refreshes them all. */
import {
  ApiError, retryOnce, threadKeys, type CloseThreadRequest, type OpenThreadRequest, type ReadThreadRequest, type SearchThreadsRequest, type SearchThreadsResponse, type ThreadMessagesResponse, type ThreadResponse, type ThreadsResponse,
  type WriteThreadRequest, useAuthed, useCore, useDebounced, useEffect, useInfiniteQuery, useMutation, useQuery, useQueryClient, useState, useTicketsFirst,
} from "@crewhub/plugin-sdk/pages";

const enc = encodeURIComponent;
const AT_ONCE = 50;

export const isOff = (e: unknown): boolean => e instanceof ApiError && e.code === "feature_off";
export const isMissing = (e: unknown): boolean => e instanceof ApiError && e.status === 404;

/** Of a project the open threads, or the closed ones. */
export function useThreads(slug: string, closed = false) {
  const core = useCore();
  return useInfiniteQuery({
    queryKey: threadKeys.list(slug, closed),
    queryFn: ({ pageParam }) => core.get<ThreadsResponse>(`/api/threads?project=${enc(slug)}&closed=${closed}${pageParam ? `&cursor=${enc(pageParam)}` : ""}`),
    initialPageParam: "",
    getNextPageParam: (page) => page.nextCursor ?? undefined,
    enabled: useAuthed() && slug !== "",
    gcTime: 0, // who leaves the page keeps no text: one that is erased meanwhile stays in no memory here
    retry: retryOnce,
  });
}

const TYPING_MS = 400;

/** The threads with these words. It waits until the typing stops, and never asks while the last search still runs: the server does one at a time for each person. What it found is forgotten as soon as
 *  other words are asked, and asked again when something changed: an erased text stays in no memory here. */
export function useSearch(slug: string, text: string) {
  const core = useCore();
  const wanted = useDebounced(text.trim(), TYPING_MS);
  const [words, setWords] = useState("");
  const query = useQuery({
    queryKey: threadKeys.search(slug, words),
    queryFn: () => core.post<SearchThreadsResponse>("/api/threads/search", { words, project: slug } satisfies Partial<SearchThreadsRequest>),
    enabled: useAuthed() && slug !== "" && words !== "",
    gcTime: 0,
    retry: (n, e) => e instanceof ApiError && e.status === 429 && n < 5, // another tab of this person searches, or two others do
    retryDelay: 1000,
  });
  const busy = query.isFetching;
  useEffect(() => { if (!busy) setWords(wanted); }, [busy, wanted]);
  return { query, on: text.trim() !== "", settled: words === text.trim() };
}

/** The last messages, and before them what "Show earlier messages" asks: the numbers have no gaps, so a page is the 50 before the first one that is here. */
export function useThread(id: string) {
  const core = useCore(), qc = useQueryClient(), ticketsFirst = useTicketsFirst();
  return useInfiniteQuery({
    queryKey: threadKeys.one(id),
    queryFn: async ({ pageParam }) => {
      const page = await core.get<ThreadMessagesResponse>(`/api/threads/${enc(id)}?${pageParam ? `after=${pageParam.after}&` : ""}limit=${pageParam ? pageParam.limit : AT_ONCE}`);
      /* Else their cards push the page away under who reads. Of messages that are here already only the new one at the end can miss a card: it comes soon, or who sent it thinks that it failed. */
      const here = qc.getQueryData<{ pageParams: unknown[] }>(threadKeys.one(id))?.pageParams.some((x) => JSON.stringify(x) === JSON.stringify(pageParam));
      await ticketsFirst(page.messages.flatMap((m) => [m.spoken, m.longer]), here ? 100 : 2000);
      return page;
    },
    initialPageParam: null as { after: number; limit: number } | null,
    getNextPageParam: (page) => {
      const first = page.messages[0]?.number ?? 1;
      const after = Math.max(0, first - 1 - AT_ONCE);
      return first > 1 ? { after, limit: first - 1 - after } : undefined;
    },
    enabled: useAuthed() && id !== "",
    gcTime: 0, // who leaves the page keeps no text: one that is erased meanwhile stays in no memory here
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

export function useCloseThread(id: string) {
  const core = useCore();
  const qc = useQueryClient();
  const at = `/api/threads/${enc(id)}`;
  return useMutation({
    mutationFn: (seen: number | null) => (seen === null ? core.post<ThreadResponse>(`${at}/reopen`) : core.post<ThreadResponse>(`${at}/close`, { seen } satisfies CloseThreadRequest)),
    onSettled: () => void qc.invalidateQueries({ queryKey: threadKeys.all }), // refused too: somebody wrote in between
  });
}

/** `number`: of the message; null: the title. */
export function useErase(id: string, number: number | null) {
  const core = useCore();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => core.post<void>(`/api/threads/${enc(id)}/${number === null ? "title" : `messages/${number}`}/erase`),
    onSettled: () => void qc.invalidateQueries({ queryKey: threadKeys.all }),
  });
}
