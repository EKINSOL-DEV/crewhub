/* CL-272: questions that wait on a person. The card carries `openQuestions` (unanswered, on an open ticket that waits on a user) and `waitingOn` says who.
   "At the top" is a DISPLAY rule for everyone who sees the board (the owner: peach, at the end, everyone) and never a write: the stored positions are not touched, and the board shows the stored order while
   a card is being dragged (a drop computes its place from the stored order only). */
import type { TicketCard } from "../../api/types";

/** Questions wait on this card, and on `meId` (the person asked). */
export const askedMe = (card: Pick<TicketCard, "openQuestions" | "waitingOn">, meId: string | undefined): boolean =>
  (card.openQuestions ?? 0) > 0 && card.waitingOn !== null && card.waitingOn !== undefined && card.waitingOn.id === meId;

/** Questions wait on a person on this card (whoever that is). */
export const hasQuestions = (card: Pick<TicketCard, "openQuestions" | "waitingOn">): boolean => (card.openQuestions ?? 0) > 0 && card.waitingOn !== null && card.waitingOn !== undefined;

/** The cards with questions waiting on a person first, for EVERYONE who sees the board, every other card in its stored order (a stable partition). */
export function liftAsked<T extends Pick<TicketCard, "openQuestions" | "waitingOn">>(cards: readonly T[]): T[] {
  return [...cards.filter(hasQuestions), ...cards.filter((c) => !hasQuestions(c))];
}
