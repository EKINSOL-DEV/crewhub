/* Pure board arithmetic: where a card lands, the optimistic cache update, and the keyboard moves. */
import { STATUSES, type BoardColumn, type Status, type TicketCard } from "../../api/types";

const GAP = 1024;

/* A board column is a status, or (CL-128, a project with the deploy feature on) the virtual column "ready for deploy": the In progress
   tickets marked for the next deploy. `BoardColumn.column` says which; an older answer without it is the status. */
export const READY = "ready_for_deploy";
export type ColumnId = Status | typeof READY;
export const colId = (c: BoardColumn): ColumnId => (c.column ?? c.status) as ColumnId;
export const statusOfColumn = (id: ColumnId): Status => (id === READY ? "in_progress" : id);
/* The columns the board shows, left to right: the five statuses, with the ready-for-deploy column after In progress when the server has it. */
export const columnOrder = (columns: BoardColumn[]): ColumnId[] => {
  const order: ColumnId[] = [...STATUSES];
  /* The five statuses always stay (a status filter makes the server answer fewer columns: the others remain as empty drop targets, as
     before CL-128); the ready-for-deploy column joins after In progress only when the server returned it. */
  if (columns.some((c) => colId(c) === READY)) order.splice(order.indexOf("in_progress") + 1, 0, READY);
  return order;
};
export const columnOfCard = (columns: BoardColumn[], id: string): ColumnId | undefined => {
  const col = columns.find((c) => c.tickets.some((t) => t.id === id));
  return col ? colId(col) : undefined;
};

export function findCard(columns: BoardColumn[], id: string): TicketCard | undefined {
  for (const c of columns) {
    const hit = c.tickets.find((t) => t.id === id);
    if (hit) return hit;
  }
  return undefined;
}

/* The `position` a card gets when it is placed at `index` of `list` (the list without the card itself). */
function positionAt(list: TicketCard[], index: number): number {
  const prev = list[index - 1]?.position;
  const next = list[index]?.position;
  if (prev !== undefined && next !== undefined) return (prev + next) / 2;
  if (prev !== undefined) return prev + GAP;
  if (next !== undefined) return next - GAP;
  return GAP;
}

/* Returns the columns with the card moved behind `afterId` (null = top of the column), or null when the card or the
   target column is not in `columns`. An anchor missing from this (filtered) view puts the card on top; the
   refetch after the move settles the exact place. */
export function moveCard(columns: BoardColumn[], id: string, column: ColumnId, afterId: string | null): BoardColumn[] | null {
  const card = findCard(columns, id);
  if (!card || !columns.some((c) => colId(c) === column)) return null;
  const without = columns.map((c) => ({ ...c, tickets: c.tickets.filter((t) => t.id !== id) }));
  return without.map((c) => {
    if (colId(c) !== column) return c;
    const at = afterId === null ? -1 : c.tickets.findIndex((t) => t.id === afterId);
    const index = at + 1;
    const moved: TicketCard = { ...card, status: statusOfColumn(column), position: positionAt(c.tickets, index) };
    return { ...c, tickets: [...c.tickets.slice(0, index), moved, ...c.tickets.slice(index)] };
  });
}

export interface Placement {
  status: ColumnId; // the column the card lands in (a status, or the ready-for-deploy column)
  afterId: string | null;
}

/* Alt + arrow keys on a focused card. Left/Right = top of the neighbouring column, Up/Down = one place. */
export function keyboardPlacement(columns: BoardColumn[], id: string, key: string): Placement | null {
  const card = findCard(columns, id);
  if (!card) return null;
  const here = columnOfCard(columns, id) ?? card.status;
  if (key === "ArrowLeft" || key === "ArrowRight") {
    const order = columnOrder(columns);
    const to = order[order.indexOf(here) + (key === "ArrowRight" ? 1 : -1)];
    return to ? { status: to, afterId: null } : null;
  }
  const list = columns.find((c) => colId(c) === here)?.tickets ?? [];
  const i = list.findIndex((t) => t.id === id);
  if (key === "ArrowUp") return i > 0 ? { status: here, afterId: list[i - 2]?.id ?? null } : null;
  if (key === "ArrowDown") return i >= 0 && i < list.length - 1 ? { status: here, afterId: list[i + 1].id } : null;
  return null;
}

/* Card ids per column, for the drag state: the five statuses always, and the ready-for-deploy column when the server returned it. */
export function idsByStatus(columns: BoardColumn[]): Record<string, string[]> {
  const ids: Record<string, string[]> = Object.fromEntries(STATUSES.map((s) => [s, [] as string[]]));
  for (const c of columns) ids[colId(c)] = c.tickets.map((t) => t.id);
  return ids;
}

export const countCards = (columns: BoardColumn[]) => columns.reduce((n, c) => n + c.tickets.length, 0);
