/* The title and state behind a ticket key in a text (CL-114, `GET /api/tickets/lookup?keys=`). Every key is its own cached query, but the
   fetches of one render pass are ONE request: a key asked for in the same tick joins the batch (at most 50 per request), so a thread of
   20 comments with 20 keys costs a single call, and a key seen before costs none until it is stale. A key the server does not answer is
   `null`: it does not exist, or the viewer may not read it, and the page cannot tell which. */
import { useQuery } from "@tanstack/react-query";
import { api } from "./client";
import type { TicketLookupItem, TicketLookupResponse } from "./types";
import { useAuthed } from "./session";

export const KEY_BATCH = 50;
export const KEY_STALE_MS = 30_000;

interface Waiter {
  resolve: (item: TicketLookupItem | null) => void;
  reject: (error: unknown) => void;
}

let waiting = new Map<string, Waiter[]>();
let timer: ReturnType<typeof setTimeout> | undefined;

async function flush(): Promise<void> {
  const batch = waiting;
  waiting = new Map();
  timer = undefined;
  const keys = [...batch.keys()];
  for (let i = 0; i < keys.length; i += KEY_BATCH) {
    const chunk = keys.slice(i, i + KEY_BATCH);
    try {
      const answer = await api.get<TicketLookupResponse>(`/api/tickets/lookup?keys=${encodeURIComponent(chunk.join(","))}`);
      const byKey = new Map(answer.tickets.map((t) => [t.key, t]));
      for (const key of chunk) for (const w of batch.get(key) ?? []) w.resolve(byKey.get(key) ?? null);
    } catch (error) {
      for (const key of chunk) for (const w of batch.get(key) ?? []) w.reject(error);
    }
  }
}

/** Ask for one key; every key asked for in the same tick travels in the same request. */
export function loadTicketKey(key: string): Promise<TicketLookupItem | null> {
  return new Promise((resolve, reject) => {
    const list = waiting.get(key) ?? [];
    list.push({ resolve, reject });
    waiting.set(key, list);
    timer ??= setTimeout(() => void flush(), 0);
  });
}

export const ticketKeyQuery = (key: string) => ["ticket-key", key] as const;

/** The card data of one key: `undefined` while it loads, `null` when there is no such readable ticket. */
export function useTicketKey(key: string) {
  return useQuery({
    queryKey: ticketKeyQuery(key),
    queryFn: () => loadTicketKey(key),
    staleTime: KEY_STALE_MS,
    retry: false,
    enabled: useAuthed(),
  });
}
