/* Arrow-key selection on the board (CL-15): from the focused card, Up/Down go to the previous/next card of the column,
   Left/Right to the card at the same height in the nearest column that has one (the last card if that column is
   shorter). Alt+arrow still MOVES a card (BoardView); Enter opens it (the card is a link). Pure, so it is unit-tested. */

export type Arrow = "ArrowUp" | "ArrowDown" | "ArrowLeft" | "ArrowRight";

export const isArrow = (key: string): key is Arrow => key === "ArrowUp" || key === "ArrowDown" || key === "ArrowLeft" || key === "ArrowRight";

/** `columns`: the card ids of each column, left to right, top to bottom. Returns the id to select, or null (an edge, or an unknown id). */
export function neighbour(columns: readonly (readonly string[])[], id: string, key: Arrow): string | null {
  const col = columns.findIndex((ids) => ids.includes(id));
  if (col < 0) return null;
  const row = columns[col].indexOf(id);
  if (key === "ArrowUp") return row > 0 ? columns[col][row - 1] : null;
  if (key === "ArrowDown") return row < columns[col].length - 1 ? columns[col][row + 1] : null;
  const step = key === "ArrowLeft" ? -1 : 1;
  for (let c = col + step; c >= 0 && c < columns.length; c += step) {
    const ids = columns[c];
    if (ids.length > 0) return ids[Math.min(row, ids.length - 1)];
  }
  return null;
}
