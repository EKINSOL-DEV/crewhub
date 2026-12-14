/* The mutation of Ready for deploy (CL-128) on a ticket and the release-repo check. The deploys router's own hooks are in api/deploys.ts. */
import { ticketPartPath } from "../../api/tickets";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { ticketKeys, boardKeys } from "../../api/keys";
import type { BoardResponse, TicketResponse } from "../../api/types";
import { useRepos } from "../../api/repos";
import { latestVersion } from "../ticket/actions";
import { moveCard, READY } from "../board/board-ops";
import { useToast } from "../Toast";
import { useT } from "../../i18n";


/* Whether the project has a release repo to deploy from (the server pins the sha of its branch). */
export function useHasReleaseRepo(slug: string, enabled: boolean): boolean | undefined {
  const repos = useRepos(enabled ? slug : "", false);
  return repos.data ? repos.data.repos.some((r) => r.isReleaseTarget && r.retiredAt === null) : undefined;
}

export interface ReadyVars {
  id: string;
  key: string;
  slug: string;
  version: number;
  ready: boolean;
}

/* Mark or unmark a ticket for the next deploy. The card jumps at once (to the top of the other column); a refusal puts every cached
   board back as it was and shows the server's message; the answer, success or not, refetches the board and the ticket. */
export function useReadyForDeploy() {
  const qc = useQueryClient();
  const { t } = useT();
  const { toast, toastError } = useToast();
  return useMutation({
    mutationFn: (v: ReadyVars) =>
      api.post<TicketResponse>(ticketPartPath(v.key, "ready-for-deploy"), { version: latestVersion(qc, v), ready: v.ready }),
    onMutate: async (v) => {
      await qc.cancelQueries({ queryKey: boardKeys.project(v.slug) });
      const snapshot = qc.getQueriesData<BoardResponse>({ queryKey: boardKeys.project(v.slug) });
      qc.setQueriesData<BoardResponse>({ queryKey: boardKeys.project(v.slug) }, (old) => {
        const moved = old && moveCard(old.columns, v.id, v.ready ? READY : "in_progress", null);
        return old && moved ? { columns: moved } : old;
      });
      return { snapshot };
    },
    onError: (err, _v, ctx) => {
      for (const [key, data] of ctx?.snapshot ?? []) qc.setQueryData(key, data);
      toastError(err);
    },
    onSuccess: (_data, v) => toast(t(v.ready ? "board.ready.marked" : "board.ready.unmarked", { key: v.key })),
    onSettled: (_data, _err, v) => {
      void qc.invalidateQueries({ queryKey: boardKeys.project(v.slug) });
      void qc.invalidateQueries({ queryKey: ticketKeys.one(v.id) });
      void qc.invalidateQueries({ queryKey: ticketKeys.one(v.key) });
    },
  });
}
