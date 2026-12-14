/* Where each arrow's label sits (CL-496 S2/S3): on its own arrow's path (the smooth S between the two handles: a point a fraction s along it is (sx + dx*s, sy + dy*s)); an arrow that crosses a column
   puts it in the last gap, before the node it arrives at. Two labels that would land on each other are pushed down one label height, so none covers another. */
import { COLUMN_GAP, NODE_W } from "./layout";
import type { Graph } from "./derive";

export interface Spot { x: number; y: number }
const HEAD = 56, ROW = 30; // the kit's node head and handle row, px
const LABEL_H = 26, LABEL_W = 190;
/* A label pushed to q.y + LABEL_H must count as clear of q. With a fractional q.y, (q.y + 26) - q.y can round to just under 26: the plain `< LABEL_H` test then pushes to the same y again for ever, and a drag (fractional positions) froze the tab (CL-496). */
const EPS = 1e-6;

export function placeLabels(graph: Graph, at: (id: string) => Spot | undefined): Map<string, Spot> {
  const rows = (id: string, side: "from" | "to") => graph.arrows.filter((r) => r[side] === id);
  const spots: { id: string; x: number; y: number }[] = [];
  for (const a of graph.arrows) {
    const from = at(a.from), to = at(a.to);
    if (!from || !to) continue;
    const sx = from.x + NODE_W, sy = from.y + HEAD + rows(a.from, "from").indexOf(a) * ROW + ROW / 2;
    const tx = to.x, ty = to.y + HEAD + rows(a.to, "to").indexOf(a) * ROW + ROW / 2;
    const dx = tx - sx;
    if (dx <= 0) continue; // a loop back: the library's own midpoint
    const s = dx > COLUMN_GAP * 1.5 ? 1 - COLUMN_GAP / 2 / dx : 0.5;
    spots.push({ id: a.id, x: sx + dx * s, y: sy + (ty - sy) * s });
  }
  spots.sort((p, q) => p.y - q.y || p.x - q.x || p.id.localeCompare(q.id));
  const placed: { x: number; y: number }[] = [];
  const out = new Map<string, Spot>();
  for (const p of spots) {
    let y = p.y;
    for (let moved = true; moved;) {
      moved = false;
      for (const q of placed) if (Math.abs(q.x - p.x) < LABEL_W && Math.abs(q.y - y) < LABEL_H - EPS) { y = q.y + LABEL_H; moved = true; }
    }
    placed.push({ x: p.x, y });
    out.set(p.id, { x: p.x, y });
  }
  return out;
}
