/* The board's move action, shared by the desktop board (drag, Alt+arrows) and the phone board (the Move sheet): one rule for both, so a move one refuses the other refuses.
   A drop on, or out of, the ready-for-deploy column (CL-128): into it only from In progress (one action marks the ticket), out of it to
   In progress unmarks it, out of it anywhere else is the ordinary move (the server clears the mark), inside it a reorder. */
import type { BoardColumn } from "../../api/types";
import { useT } from "../../i18n";
import { useReadyForDeploy } from "../deploy/queries";
import { useToast } from "../Toast";
import { columnOfCard, READY, statusOfColumn } from "./board-ops";
import type { MoveRequest } from "./BoardView";
import { useMoveTicket } from "./queries";

export function useBoardMove(slug: string, columns: BoardColumn[]): (m: MoveRequest) => void {
  const { t } = useT();
  const move = useMoveTicket(slug);
  const ready = useReadyForDeploy();
  const { toast } = useToast();
  return (m) => {
    const from = columnOfCard(columns, m.id);
    const target = { id: m.id, key: m.key, slug, version: m.version };
    if (m.status === READY && from === "in_progress") ready.mutate({ ...target, ready: true });
    else if (m.status === READY && from !== READY) toast(t("board.ready.onlyInProgress"));
    else if (from === READY && m.status === "in_progress") ready.mutate({ ...target, ready: false });
    else move.mutate({ ...m, status: statusOfColumn(m.status), column: m.status });
  };
}
