/* CL-719: the Review column always shows the subtasks that are in Review, also while the Subtasks filter is off (the default). The board's own answer holds
   the tickets; a second answer of the same filters with `subtasks: "only"` holds the subtasks. This is the one place that merges them, for the desktop board,
   the phone board and the ticket page's "next in Review": the subtasks of Review stand AFTER the column's tickets, by parent, then in their own order. */
import type { BoardColumn, TicketCard } from "../../api/types";
import { colId } from "./board-ops";

const reviewOf = (columns: BoardColumn[]) => columns.find((c) => colId(c) === "review");

/** `columns` with the Review cards of `subtaskColumns` appended to its Review column (none twice); other columns and a board without Review are returned as they are. */
export function withReviewSubtasks(columns: BoardColumn[], subtaskColumns: BoardColumn[] | undefined): BoardColumn[] {
  const review = reviewOf(columns);
  const extra = reviewOf(subtaskColumns ?? [])?.tickets;
  if (!review || !extra?.length) return columns;
  const have = new Set(review.tickets.map((c) => c.id));
  const added: TicketCard[] = extra
    .map((card, i) => ({ card, i }))
    .filter(({ card }) => !have.has(card.id))
    .sort((a, b) => (a.card.parentKey ?? "").localeCompare(b.card.parentKey ?? "", "en", { numeric: true }) || a.i - b.i)
    .map(({ card }) => card);
  if (added.length === 0) return columns;
  return columns.map((c) => (c === review ? { ...c, tickets: [...c.tickets, ...added] } : c));
}
