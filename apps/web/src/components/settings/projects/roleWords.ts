/* The words for an action and for a move of a ticket on the roles page. What the answer does not name shows its id; without an answer a move is read from its id, and an action
   is said to have no name here. */
import type { PermissionAction } from "../../../api/types";
import { useT } from "../../../i18n";

export const NOBODY = "none";
/** Not a move of a ticket, and still the rule for the move there is asked. */
const NO_MOVE: Record<string, string> = { "intake:admit_planned": "roleContents.move.admit_planned", "create:done": "roleContents.move.create_done" };
const OWN_WORDS = new Set(["to_rejected", "to_plain", "new_reason"]);

/** The longer text of an action, for under its name: only when it says more. */
export const detailOf = (action: Pick<PermissionAction, "more" | "summary"> | undefined) => (action?.more ? action.summary : undefined);

type Named = { actions: Pick<PermissionAction, "id" | "name">[]; transitions: { id: string; from: string; to: string; effect: string }[] };

/** `move:backlog>planned:open` as the answer would name it. */
function readMove(id: string) {
  const found = /^move:(\w+)>(\w+):(\w+)$/.exec(id);
  return found ? { id, from: found[1], to: found[2], effect: found[3] } : undefined;
}

/** In a list of what somebody may do, a move says that it is one: between "Write comments" and "Close a ticket", "Backlog to Planned" alone does not. */
export function useSentence(words: (id: string) => string) {
  const { t } = useT();
  return (id: string): string => {
    const move = readMove(id);
    if (!move || OWN_WORDS.has(move.effect)) return words(id);
    return move.from === move.to ? t("roleContents.move.withinLine", { status: t(`status.${move.to}`) }) : t("roleContents.move.line", { move: words(id) });
  };
}

export function useRoleWords(data: Named | undefined) {
  const { t } = useT();
  const actions = new Map(data?.actions.map((a) => [a.id, a.name]));
  const moves = new Map(data?.transitions.map((m) => [m.id, m]));
  return (id: string): string => {
    if (id === NOBODY) return t("roleContents.nobody");
    if (Object.hasOwn(NO_MOVE, id)) return t(NO_MOVE[id]);
    const move = moves.get(id) ?? (data ? undefined : readMove(id));
    if (!move) return actions.get(id) ?? (data ? id : t("roleContents.noName"));
    if (OWN_WORDS.has(move.effect)) return t(`roleContents.move.${move.effect}`);
    const to = t(`status.${move.to}`);
    if (move.from === move.to) return t("roleContents.move.within", { status: to });
    return t(move.effect === "rejected" ? "roleContents.move.rejected" : "roleContents.move", { from: t(`status.${move.from}`), to });
  };
}
