/* The words for an action and for a move of a ticket on the roles page. What the answer does not name shows its id. */
import type { PermissionAction } from "../../../api/types";
import { useT } from "../../../i18n";

export const NOBODY = "none";
/** Not a move of a ticket, and still the rule for the move there is asked. */
const NO_MOVE: Record<string, string> = { "intake:admit_planned": "roleContents.move.admit_planned", "create:done": "roleContents.move.create_done" };
const OWN_WORDS = new Set(["to_rejected", "to_plain", "new_reason"]);

/** The longer text of an action, for under its name: only when it says more. */
export const detailOf = (action: Pick<PermissionAction, "more" | "summary"> | undefined) => (action?.more ? action.summary : undefined);

type Named = { actions: Pick<PermissionAction, "id" | "name">[]; transitions: { id: string; from: string; to: string; effect: string }[] };

export function useRoleWords(data: Named | undefined) {
  const { t } = useT();
  const actions = new Map(data?.actions.map((a) => [a.id, a.name]));
  const moves = new Map(data?.transitions.map((m) => [m.id, m]));
  return (id: string): string => {
    if (id === NOBODY) return t("roleContents.nobody");
    if (Object.hasOwn(NO_MOVE, id)) return t(NO_MOVE[id]);
    const move = moves.get(id);
    if (!move) return actions.get(id) ?? id;
    if (OWN_WORDS.has(move.effect)) return t(`roleContents.move.${move.effect}`);
    const to = t(`status.${move.to}`);
    if (move.from === move.to) return t("roleContents.move.within", { status: to });
    return t(move.effect === "rejected" ? "roleContents.move.rejected" : "roleContents.move", { from: t(`status.${move.from}`), to });
  };
}
