import { describe, expect, it } from "vitest";
import type { BoardColumn, TicketCard } from "../../api/types";
import { countCards } from "./board-ops";
import { withReviewSubtasks } from "./reviewSubtasks";

const card = (key: string, parentKey: string | null = null): TicketCard => ({ id: `tk_${key}`, key, parentKey }) as TicketCard;
const column = (status: string, ...tickets: TicketCard[]): BoardColumn => ({ status, column: status, tickets }) as BoardColumn;
const keys = (columns: BoardColumn[], status: string) => columns.find((c) => c.status === status)?.tickets.map((c) => c.key);

describe("CL-719: the Review column shows the subtasks that are in Review", () => {
  it("with the default filter they stand after the tickets, by parent then in their own order, and are counted; with `include` nothing is added twice", () => {
    const board = [column("planned", card("AP-1")), column("review", card("AP-2"), card("AP-3"))];
    const subtasks = [column("review", card("AP-9.2", "AP-9"), card("AP-4.10", "AP-4"), card("AP-4.2", "AP-4"))];
    const merged = withReviewSubtasks(board, subtasks);
    expect(keys(merged, "review")).toEqual(["AP-2", "AP-3", "AP-4.10", "AP-4.2", "AP-9.2"]);
    expect(countCards(merged)).toBe(countCards(board) + 3);
    expect(keys(merged, "planned")).toEqual(["AP-1"]); // the other columns stay as they are
    const included = [column("review", card("AP-2"), card("AP-4.2", "AP-4"))]; // the filter is `include`: the board already holds the subtask
    expect(keys(withReviewSubtasks(included, [column("review", card("AP-4.2", "AP-4"))]), "review")).toEqual(["AP-2", "AP-4.2"]);
  });
});
