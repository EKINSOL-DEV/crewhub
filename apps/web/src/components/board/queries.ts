/* The board's two actions that are tied to what is on screen: archive with its toasts, and the optimistic move of a card. The ticket list and one ticket's archive
   request are in api/tickets.ts, the board's own read in api/board.ts, the project archive's in api/archive.ts. */
import { ticketPartPath, useArchiveTicket, type ArchiveVars } from "../../api/tickets";
import { useMutation, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { ticketKeys, boardKeys, waitingKeys } from "../../api/keys";
import { useProjects } from "../../api/projects";
import { projectKeys } from "../../api/projects";
import { useAuthed } from "../../api/session";
import type {
  BoardColumn, BoardResponse,
  MoveTicketRequest, MoveTicketResponse, Status,
} from "../../api/types";
import { useT } from "../../i18n";
import { latestVersion } from "../ticket/actions";
import { useToast } from "../Toast";
import { columnOfCard, findCard, moveCard, type ColumnId } from "./board-ops";


const OLD_DAYS = 30;

/* Unarchive or archive with the toasts: `closedAt` (unarchive only) tells whether the ticket left the board's 30-day window. */
export function useArchiveActions() {
  const { t } = useT();
  const qc = useQueryClient();
  const { toast, toastError } = useToast();
  const unarchive = useArchiveTicket(
    "unarchive",
    (k) => {
      const old = k.closedAt != null && Date.now() - new Date(k.closedAt).getTime() > OLD_DAYS * 86_400_000;
      toast(t("archive.unarchived", { key: k.key }), old ? t("archive.unarchivedOld") : undefined);
    },
    toastError,
  );
  const archive = useArchiveTicket("archive", (k) => toast(t("archive.archived", { key: k.key })), toastError);
  return {
    pending: unarchive.isPending || archive.isPending,
    /* The newest version any cache holds, like the other quick actions (T35). */
    unarchive: (k: Required<ArchiveVars>) => unarchive.mutate({ ...k, version: latestVersion(qc, k) }),
    archive: (k: ArchiveVars) => archive.mutate({ ...k, version: latestVersion(qc, k) }),
  };
}

export interface MoveVars {
  id: string;
  key: string;
  status: Status;
  /* The column the card lands in when it is not the status's own (the ready-for-deploy column, CL-128). */
  column?: ColumnId;
  afterId: string | null;
  /* The version the card had when it was dragged; the version in the cache at send time wins. */
  version: number;
}

type Snapshot = [readonly unknown[], BoardResponse | undefined][];

function patchBoards(qc: QueryClient, slug: string, fn: (columns: BoardColumn[]) => BoardColumn[]) {
  qc.setQueriesData<BoardResponse>({ queryKey: boardKeys.project(slug) }, (old) => (old ? { columns: fn(old.columns) } : old));
}

/* Optimistic move: the card jumps at once, the server answer replaces version/position, and a 409/400 puts the
   board back exactly as it was and shows a toast. Moves of one project run one after the other so that the second
   uses the version the first one produced. */
export function useMoveTicket(slug: string) {
  const qc = useQueryClient();
  const { toastError } = useToast();
  return useMutation({
    scope: { id: `board-move:${slug}` },
    mutationFn: (v: MoveVars) => {
      const current = qc
        .getQueriesData<BoardResponse>({ queryKey: boardKeys.project(slug) })
        .map(([, data]) => (data ? findCard(data.columns, v.id) : undefined))
        .find(Boolean);
      const body: MoveTicketRequest = { version: current?.version ?? v.version, status: v.status, afterId: v.afterId };
      return api.post<MoveTicketResponse>(ticketPartPath(v.id, "move"), body);
    },
    onMutate: async (v) => {
      await qc.cancelQueries({ queryKey: boardKeys.project(slug) });
      const snapshot: Snapshot = qc.getQueriesData<BoardResponse>({ queryKey: boardKeys.project(slug) });
      patchBoards(qc, slug, (columns) => {
        const moved = moveCard(columns, v.id, v.column ?? v.status, v.afterId) ?? columns;
        /* A move to Done clears "waiting on" on the server (CL-28); show it at once. */
        return v.status === "done" ? moved.map((c) => ({ ...c, tickets: c.tickets.map((t) => (t.id === v.id ? { ...t, waitingOn: null } : t)) })) : moved;
      });
      return { snapshot };
    },
    onError: (err, v, ctx) => {
      /* Put back only the card that failed: versions and other cards come from the current cache (a refetch or a
         second move may have changed them since the snapshot). */
      for (const [key, before] of ctx?.snapshot ?? []) {
        const orig = before && findCard(before.columns, v.id);
        if (!before || !orig) continue;
        const home = columnOfCard(before.columns, v.id) ?? orig.status;
        const column = before.columns.find((c) => (c.column ?? c.status) === home)?.tickets ?? [];
        const at = column.findIndex((t) => t.id === v.id);
        qc.setQueryData<BoardResponse>(key, (cur) => {
          const back = cur && moveCard(cur.columns, v.id, home, at > 0 ? column[at - 1].id : null);
          if (!cur || !back) return cur;
          return { columns: back.map((c) => ({ ...c, tickets: c.tickets.map((t) => (t.id === v.id ? { ...t, position: orig.position } : t)) })) };
        });
      }
      toastError(err);
    },
    onSuccess: ({ ticket }) =>
      patchBoards(qc, slug, (columns) =>
        columns.map((c) => ({
          ...c,
          tickets: c.tickets.map((t) => (t.id === ticket.id ? { ...t, status: ticket.status, pluginStatus: ticket.pluginStatus, position: ticket.position, version: ticket.version } : t)),
        })),
      ),
    onSettled: (_data, _err, v) => {
      void qc.invalidateQueries({ queryKey: boardKeys.project(slug) });
      void qc.invalidateQueries({ queryKey: ticketKeys.one(v.id) });
      void qc.invalidateQueries({ queryKey: ticketKeys.one(v.key) });
      void qc.invalidateQueries({ queryKey: projectKeys.all });
      void qc.invalidateQueries({ queryKey: waitingKeys.all });
    },
  });
}

export const useProjectsAuthed = () => useProjects(useAuthed());
