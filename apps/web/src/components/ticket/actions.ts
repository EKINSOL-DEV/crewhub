/* Quick ticket actions, in one place (T35, CL-19/CL-20): assign to me / to the project's lead, unassign, wait on me,
   clear waiting, move (top of the column), priority, quick comment, copy link, open in a new tab. The property panel's
   buttons and the card / row context menu both call these. Every write sends the newest version any cache holds for the
   ticket, a 409 shows the "changed elsewhere" toast and refetches, and a success updates the ticket, board and list
   caches at once before the background refetch settles them. */
import { ticketPartPath, ticketPath } from "../../api/tickets";
import { useQueryClient, type InfiniteData, type QueryClient } from "@tanstack/react-query";
import { useMemo, useSyncExternalStore } from "react";
import { api, ApiError } from "../../api/client";
import { keys, ticketKeys, ticketListKeys, boardKeys, projectKeys, activityKeys, waitingKeys } from "../../api/keys";
import type {
  BoardResponse, CommentResponse, LabelOut, MoveTicketRequest, MoveTicketResponse, PatchTicketRequest, PrincipalRef, Priority,
  PluginStatusOut, ProjectsResponse, Resolution, Status, Ticket, TicketResponse, TicketsResponse,
} from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { findCard, moveCard } from "../board/board-ops";
import { useToast } from "../Toast";

/* What an action needs to know about the ticket it acts on: a board card, a list row or the open ticket all fit. */
export interface ActionTarget {
  id: string;
  key: string;
  /** Project slug: names the caches to update and finds the lead. */
  slug: string;
  version: number;
  status: Status;
  /** `rejected`: a Done ticket closed as won't do (CL-89). */
  resolution?: Resolution | null;
  /** A plugin's word on the status (CL-854). */
  pluginStatus?: PluginStatusOut | null;
  priority: Priority;
  assignee: PrincipalRef | null;
  waitingOn: PrincipalRef | null;
  /** The labels the ticket carries (a card and a list row have them); needed for the Labels submenu only. */
  labels?: readonly LabelOut[];
}

/* Names the system reads (smoke, release, awaiting-deploy): the server refuses them for project labels and the UI does
   not offer them for toggling. A ticket that carries one keeps it whatever is toggled. */
export const RESERVED_LABELS: readonly string[] = ["smoke", "release", "awaiting-deploy"];
export const isReservedLabel = (name: string) => RESERVED_LABELS.includes(name.trim().toLowerCase());

type Translate = (key: string, vars?: Record<string, string | number>) => string;

export interface ActionDeps {
  qc: QueryClient;
  /** The signed-in principal's id. */
  meId: string | undefined;
  t: Translate;
  toast: (title: string, body?: string) => void;
  toastError: (err: unknown) => void;
  /** Copies text to the clipboard. */
  writeClipboard?: (text: string) => Promise<void>;
  /** Opens a URL in a new tab. */
  openUrl?: (url: string) => void;
}


export const ticketUrl = (key: string) => `${window.location.origin}/t/${key}`;

/* The project's lead, from the projects cache. */
export function leadOf(qc: QueryClient, slug: string): PrincipalRef | null {
  return qc.getQueryData<ProjectsResponse>(keys.projects)?.projects.find((p) => p.slug === slug)?.lead ?? null;
}

/* The newest version any cache holds for the ticket (versions only grow), else the one the caller saw. */
export function latestVersion(qc: QueryClient, target: Pick<ActionTarget, "id" | "key" | "slug" | "version">): number {
  const seen = [target.version];
  for (const ref of [target.key, target.id]) {
    const t = qc.getQueryData<TicketResponse>(ticketKeys.one(ref))?.ticket;
    if (t) seen.push(t.version);
  }
  for (const [, data] of qc.getQueriesData<BoardResponse>({ queryKey: boardKeys.project(target.slug) })) {
    const card = data && findCard(data.columns, target.id);
    if (card) seen.push(card.version);
  }
  for (const [, data] of qc.getQueriesData<InfiniteData<TicketsResponse>>({ queryKey: ticketListKeys.project(target.slug) })) {
    for (const page of data?.pages ?? []) for (const row of page.tickets) if (row.id === target.id) seen.push(row.version);
  }
  return Math.max(...seen);
}

/* The fields a board card and a list row show and a move or patch answer carries. Only these go into those caches. */
const SHOWN = ["status", "pluginStatus", "resolution", "resolutionReason", "priority", "position", "version", "assignee", "waitingOn", "labels", "updatedAt"] as const;
type Shown = Pick<Ticket, (typeof SHOWN)[number]>;
function shownOf(answer: { id: string } & Partial<Shown>): Partial<Shown> {
  const out: Record<string, unknown> = {};
  for (const k of SHOWN) if (answer[k] !== undefined) out[k] = answer[k];
  return out as Partial<Shown>;
}

/* Writes a server answer into every cache that shows the ticket. `move` re-seats the card in its board column. */
function writeCaches(qc: QueryClient, target: ActionTarget, answer: { id: string } & Partial<Shown>, move?: { status: Status; afterId: string | null }) {
  const { id } = answer;
  const rest = shownOf(answer);
  qc.setQueriesData<BoardResponse>({ queryKey: boardKeys.project(target.slug) }, (old) => {
    if (!old) return old;
    const seated = move ? (moveCard(old.columns, id, move.status, move.afterId) ?? old.columns) : old.columns;
    return { columns: seated.map((c) => ({ ...c, tickets: c.tickets.map((x) => (x.id === id ? { ...x, ...rest } : x)) })) };
  });
  qc.setQueriesData<InfiniteData<TicketsResponse>>({ queryKey: ticketListKeys.project(target.slug) }, (old) =>
    old ? { ...old, pages: old.pages.map((p) => ({ ...p, tickets: p.tickets.map((x) => (x.id === id ? { ...x, ...rest } : x)) })) } : old,
  );
  for (const ref of [target.key, target.id]) {
    qc.setQueryData<TicketResponse>(ticketKeys.one(ref), (cur) => (cur ? { ticket: { ...cur.ticket, ...rest } } : cur));
  }
}

/* -- one quick action at a time per ticket ------------------------------------------------------------------------ */
/* A second write while one is in flight would send the same version and 409 itself. The buttons and chip menus read this
   to disable themselves; the actions refuse to start meanwhile. */
const inflight = new Set<string>();
const listeners = new Set<() => void>();
const subscribe = (fn: () => void) => (listeners.add(fn), () => void listeners.delete(fn));
async function exclusive(id: string, run: () => Promise<boolean>): Promise<boolean> {
  if (inflight.has(id)) return false;
  inflight.add(id);
  listeners.forEach((fn) => fn());
  try {
    return await run();
  } finally {
    inflight.delete(id);
    listeners.forEach((fn) => fn());
  }
}
/** True while a quick action on this ticket is running. */
export function useTicketBusy(id: string): boolean {
  return useSyncExternalStore(subscribe, () => inflight.has(id));
}

/* Longest comment body the API takes (64 KiB of UTF-8). */
export const MAX_COMMENT_BYTES = 64 * 1024;

function settle(qc: QueryClient, target: ActionTarget) {
  for (const key of [boardKeys.project(target.slug), ticketListKeys.project(target.slug), ticketKeys.one(target.key), ticketKeys.one(target.id), projectKeys.all, activityKeys.all, waitingKeys.all]) {
    void qc.invalidateQueries({ queryKey: key });
  }
}

/* A refused subtask rule is its own message (toastError), not the "changed elsewhere" conflict. */
const SUBTASK_REFUSALS = new Set<string>(["subtasks_open", "parent_closed"]);

export function createTicketActions(deps: ActionDeps) {
  const { qc, meId, t, toast, toastError } = deps;

  const fail = (target: ActionTarget, e: unknown) => {
    if (e instanceof ApiError && e.status === 409 && !SUBTASK_REFUSALS.has(e.code)) {
      toast(t("ticket.conflictTitle"), t("ticket.conflictHint"));
      settle(qc, target);
    } else toastError(e);
  };

  const patch = (target: ActionTarget, fields: Omit<PatchTicketRequest, "version">) => exclusive(target.id, () => send(target, fields));
  async function send(target: ActionTarget, fields: Omit<PatchTicketRequest, "version">): Promise<boolean> {
    const body: PatchTicketRequest = { version: latestVersion(qc, target), ...fields };
    try {
      const { ticket } = await api.patch<TicketResponse>(ticketPath(target.id), body);
      await qc.cancelQueries({ queryKey: ticketKeys.one(target.key) });
      writeCaches(qc, target, ticket);
      qc.setQueryData<TicketResponse>(ticketKeys.one(target.key), { ticket });
      toast(t("ticket.saved", { key: target.key }));
      settle(qc, target);
      return true;
    } catch (e) {
      fail(target, e);
      return false;
    }
  }

  /* -- labels: several toggles in a row --------------------------------------------------------------------------------- */
  /* The menu stays open, so toggles come quickly. Each one shows at once (optimistic) and the PATCHes go one after the other
     from the last CONFIRMED set, so none sends a stale version and none undoes another. The first failure drops the toggles
     behind it (they were built on a state the server refused) and refetches, which also rolls the display back. */
  const labelQueues = new Map<string, { confirmed: string[]; pending: { label: LabelOut; on: boolean }[]; running: boolean; done: Promise<void>; seen: Map<string, LabelOut> }>();
  const applyIntent = (ids: string[], id: string, on: boolean) => (on ? [...ids.filter((x) => x !== id), id] : ids.filter((x) => x !== id));
  const showLabels = (target: ActionTarget, st: { confirmed: string[]; pending: { label: LabelOut; on: boolean }[]; seen: Map<string, LabelOut> }, known: LabelOut[]) => {
    let ids = st.confirmed;
    for (const p of st.pending) ids = applyIntent(ids, p.label.id, p.on);
    const byId = new Map([...known, ...st.seen.values()].map((l) => [l.id, l]));
    for (const p of st.pending) byId.set(p.label.id, p.label);
    const labels = ids.map((id) => byId.get(id)).filter((l): l is LabelOut => !!l);
    writeCaches(qc, target, { id: target.id, labels } as { id: string } & Partial<Shown>);
  };
  const cachedLabels = (target: ActionTarget): LabelOut[] => {
    let best: { version: number; labels: readonly LabelOut[] } | null = target.labels ? { version: target.version, labels: target.labels } : null;
    const consider = (version: number, labels: readonly LabelOut[] | undefined) => {
      if (labels && (!best || version >= best.version)) best = { version, labels };
    };
    for (const ref of [target.key, target.id]) {
      const t = qc.getQueryData<TicketResponse>(ticketKeys.one(ref))?.ticket;
      if (t) consider(t.version, t.labels);
    }
    for (const [, data] of qc.getQueriesData<BoardResponse>({ queryKey: boardKeys.project(target.slug) })) {
      const card = data && findCard(data.columns, target.id);
      if (card) consider(card.version, card.labels);
    }
    return [...((best as { labels: readonly LabelOut[] } | null)?.labels ?? [])];
  };
  function drainLabels(target: ActionTarget): Promise<void> {
    const st = labelQueues.get(target.id);
    if (!st) return Promise.resolve();
    if (st.running) return st.done;
    st.running = true;
    st.done = runLabels(target, st);
    return st.done;
  }
  async function runLabels(target: ActionTarget, st: NonNullable<ReturnType<typeof labelQueues.get>>) {
    try {
      while (st.pending.length > 0) {
        while (inflight.has(target.id)) await new Promise((r) => setTimeout(r, 40)); // another quick action is writing
        const next = st.pending[0]!;
        const ids = applyIntent(st.confirmed, next.label.id, next.on);
        if (ids.length === st.confirmed.length && ids.every((id, i) => id === st.confirmed[i])) {
          st.pending.shift(); // already so on the server
          continue;
        }
        const done = await exclusive(target.id, async () => {
          try {
            const { ticket } = await api.patch<TicketResponse>(ticketPath(target.id), { version: latestVersion(qc, target), labels: ids });
            await qc.cancelQueries({ queryKey: ticketKeys.one(target.key) });
            st.pending.shift();
            st.confirmed = ticket.labels.map((l) => l.id);
            for (const l of ticket.labels) st.seen.set(l.id, l);
            writeCaches(qc, target, ticket);
            qc.setQueryData<TicketResponse>(ticketKeys.one(target.key), { ticket });
            showLabels(target, st, ticket.labels); // the toggles still waiting stay on screen
            return true;
          } catch (e) {
            st.pending.length = 0; // the rest was built on this one
            showLabels(target, st, []); // any error: back to the last confirmed set on screen,
            fail(target, e); // the message (409: the changed-elsewhere hint),
            settle(qc, target); // and the server's truth from a refetch
            return false;
          }
        });
        if (!done) return;
      }
      settle(qc, target);
    } finally {
      st.running = false;
      if (st.pending.length === 0) labelQueues.delete(target.id);
    }
  }
  /** Turns `label` on or off for the ticket: shown at once, written in turn. The promise settles when the queue is empty. */
  const toggleLabel = (target: ActionTarget, label: LabelOut, on: boolean): Promise<void> => {
    /* An archived ticket is not in the board or the list, so no menu opens for it; the server refuses the write anyway (409/400) and the rollback above shows it. */
    let st = labelQueues.get(target.id);
    if (!st) {
      const shown = cachedLabels(target);
      st = { confirmed: shown.map((l) => l.id), pending: [], running: false, done: Promise.resolve(), seen: new Map(shown.map((l) => [l.id, l])) };
      labelQueues.set(target.id, st);
    }
    st.pending.push({ label, on });
    st.seen.set(label.id, label);
    showLabels(target, st, cachedLabels(target));
    return drainLabels(target);
  };

  /* Done on a rejected ticket says `resolution: null` out loud: a reorder inside Done would keep the rejection (CL-89). */
  const setStatus = (target: ActionTarget, status: Status, word?: string | null) =>
    exclusive(target.id, () => move(target, status, { ...(status === "done" && target.resolution === "rejected" ? { resolution: null } : {}), ...(word === undefined ? {} : { pluginStatus: word }) }));
  /** Closes the ticket as rejected (won't do) with a required reason; a person's act, the server refuses an agent. */
  const reject = (target: ActionTarget, reason: string) =>
    exclusive(target.id, () => move(target, "done", { resolution: "rejected", reason: reason.trim() }, t("actions.rejected", { key: target.key })));
  async function move(target: ActionTarget, status: Status, extra: Pick<MoveTicketRequest, "resolution" | "reason" | "pluginStatus"> = {}, saved?: string): Promise<boolean> {
    const afterId = null;
    const body: MoveTicketRequest = { version: latestVersion(qc, target), status, afterId, ...extra };
    try {
      const { ticket } = await api.post<MoveTicketResponse>(ticketPartPath(target.id, "move"), body);
      writeCaches(qc, target, ticket, { status: ticket.status, afterId });
      toast(saved ?? t("ticket.saved", { key: target.key }));
      settle(qc, target);
      return true;
    } catch (e) {
      fail(target, e);
      return false;
    }
  }

  const quickComment = (target: ActionTarget, bodyMarkdown: string) => exclusive(target.id, () => comment(target, bodyMarkdown));
  async function comment(target: ActionTarget, bodyMarkdown: string): Promise<boolean> {
    const text = bodyMarkdown.trim();
    if (!text) return false;
    if (new TextEncoder().encode(text).length > MAX_COMMENT_BYTES) {
      toast(t("actions.commentTooLong", { max: MAX_COMMENT_BYTES / 1024 }));
      return false;
    }
    try {
      await api.post<CommentResponse>(ticketPartPath(target.id, "comments"), { bodyMarkdown: text });
      toast(t("actions.commented", { key: target.key }));
      settle(qc, target);
      return true;
    } catch (e) {
      fail(target, e);
      return false;
    }
  }

  const copyLink = async (target: Pick<ActionTarget, "key">) => {
    try {
      await (deps.writeClipboard ?? ((s: string) => navigator.clipboard.writeText(s)))(ticketUrl(target.key));
      toast(t("actions.linkCopied", { key: target.key }));
    } catch (e) {
      toastError(e);
    }
  };

  return {
    /** The lead of the ticket's project, or null. */
    leadOf: (target: Pick<ActionTarget, "slug">) => leadOf(qc, target.slug),
    assignToMe: (target: ActionTarget) => (meId ? patch(target, { assigneeId: meId }) : Promise.resolve(false)),
    assignToLead: async (target: ActionTarget) => {
      const lead = leadOf(qc, target.slug);
      return lead ? patch(target, { assigneeId: lead.id }) : false;
    },
    unassign: (target: ActionTarget) => patch(target, { assigneeId: null }),
    waitOnMe: (target: ActionTarget) => (meId ? patch(target, { waitingOnId: meId }) : Promise.resolve(false)),
    clearWaiting: (target: ActionTarget) => patch(target, { waitingOnId: null }),
    setStatus,
    reject,
    setPriority: (target: ActionTarget, priority: Priority) => patch(target, { priority }),
    toggleLabel,
    quickComment,
    copyLink,
    openInNewTab: (target: Pick<ActionTarget, "key">) => (deps.openUrl ?? ((u: string) => void window.open(u, "_blank", "noopener")))(ticketUrl(target.key)),
  };
}

export type TicketActions = ReturnType<typeof createTicketActions>;

export function useTicketActions(): TicketActions {
  const qc = useQueryClient();
  const { t } = useT();
  const { toast, toastError } = useToast();
  const { principal } = useSession();
  const meId = principal?.id;
  return useMemo(() => createTicketActions({ qc, meId, t, toast, toastError }), [qc, meId, t, toast, toastError]);
}

/* Which quick actions still change something for this ticket (a button or menu row that would be a no-op is hidden). */
export function availableActions(target: ActionTarget, meId: string | undefined, lead: PrincipalRef | null) {
  return {
    assignToMe: !!meId && target.assignee?.id !== meId,
    assignToLead: !!lead && lead.id !== meId && target.assignee?.id !== lead.id,
    unassign: target.assignee !== null,
    waitOnMe: !!meId && target.waitingOn?.id !== meId,
    clearWaiting: target.waitingOn !== null,
  };
}
