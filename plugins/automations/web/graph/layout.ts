/* Where the graph's nodes sit (CL-496 S2, design note §6). Saved positions win. A node without one gets a computed position ONCE (a column by kind: moments on the left, who and label
   on the right, the next free slot below the lowest node of that column, in the order `deriveGraph` lists them); the caller keeps it, so the layout is never recomputed when automations change. */
import { type AutomationLayoutPoint } from "@crewhub/plugin-sdk/pages";
import { rowsOf, type Graph } from "./derive";

export type Points = Record<string, AutomationLayoutPoint>;

/* CL-519: a box put on the graph with the toolbar is KEPT: its position is saved under `k:<node id>` in the same layout object (the server stores any id of 1-64 characters of [a-z0-9:_-], at most 200 of
   them, 32 KB: an unconnected box is just one more entry, so the layout API needs no change). A node with such an entry stays on the graph until the person removes it, with or without an automation. */
export const KEPT = "k:";
export const MAX_NODES = 200;
export const keptKey = (id: string) => `${KEPT}${id}`;
export const keptIdsOf = (nodes: Points): string[] => Object.keys(nodes).filter((k) => k.startsWith(KEPT)).map((k) => k.slice(KEPT.length));

/** The kit's sizes in px at a 16px root (`.card-node`: --node-w 15.625rem, head 3.5rem, row 1.875rem, pad 0.75rem). */
export const NODE_W = 250;
const HEAD = 56, ROW = 30, PAD = 12;
/* Columns are one node wide plus COLUMN_GAP: the gap holds an arrow's label (chip-edge max-width 17rem = 272px), so a label never lands on a node. */
export const COLUMN_GAP = 300;
const GAP = 28, LEFT = 28, TOP = 28;
const COLUMN_W = NODE_W + COLUMN_GAP;

/** The rows a node draws: one per arrow on its busier side, and the spare row that starts a new arrow (arrows IN: every node; arrows OUT: a Moment only). The layout always counts the spare rows. */
export const rowCount = (graph: Graph, id: string) => {
  const { ins, outs } = rowsOf(graph, id);
  const moment = graph.nodes.find((n) => n.id === id)?.kind === "moment";
  return Math.max(1, ins.length + 1, outs.length + (moment ? 1 : 0));
};
export const nodeHeight = (rows: number) => HEAD + rows * ROW + PAD;

/** The column of each moment: a moment an arrow moves INTO sits one column right of the one it moves FROM (back-edges that would close a loop are ignored); who and label nodes are the last column. */
function columns(graph: Graph): Map<string, number> {
  const moments = graph.nodes.filter((n) => n.kind === "moment").map((n) => n.id);
  const next = new Map<string, string[]>(moments.map((id) => [id, []]));
  for (const r of graph.arrows) if (next.has(r.from) && next.has(r.to)) next.get(r.from)!.push(r.to);
  const col = new Map<string, number>(moments.map((id) => [id, 0]));
  const state = new Map<string, 1 | 2>(); // 1 = on the DFS stack, 2 = done
  const visit = (id: string) => {
    state.set(id, 1);
    for (const to of next.get(id) ?? []) {
      if (state.get(to) === 1) continue; // a back-edge: it would make a loop
      col.set(to, Math.max(col.get(to) ?? 0, (col.get(id) ?? 0) + 1));
      if (state.get(to) !== 2) visit(to);
    }
    state.set(id, 2);
  };
  for (const id of moments) if (!state.has(id)) visit(id);
  const last = Math.max(0, ...col.values()) + 1;
  const out = new Map<string, number>(col);
  for (const n of graph.nodes) if (n.kind !== "moment") out.set(n.id, last);
  return out;
}

/** Positions for every node of the graph: the ones already known are kept as they are, the missing ones are placed once. */
export function placeNodes(graph: Graph, known: Points): Points {
  const out: Points = {};
  const col = columns(graph);
  const bottom = new Map<number, number>();
  const low = (c: number) => bottom.get(c) ?? TOP - GAP;
  for (const n of graph.nodes) {
    const p = known[n.id];
    if (!p) continue;
    out[n.id] = p;
    const c = col.get(n.id) ?? 0;
    bottom.set(c, Math.max(low(c), p.y + nodeHeight(rowCount(graph, n.id))));
  }
  for (const n of graph.nodes) {
    if (out[n.id]) continue;
    const c = col.get(n.id) ?? 0;
    const p = { x: LEFT + c * COLUMN_W, y: low(c) + GAP };
    out[n.id] = p;
    bottom.set(c, p.y + nodeHeight(rowCount(graph, n.id)));
  }
  return out;
}

/** Where a box put on the graph lands: the middle of what the person sees (`view`, flow coordinates), else the nearest free place around it (a node's width / height away), preferring one that is in view; the middle when nothing is free. */
export function freeSpot(view: { x: number; y: number; width: number; height: number }, height: number, taken: { x: number; y: number; h: number }[]): { x: number; y: number } {
  const x0 = Math.round(view.x + Math.max(0, (view.width - NODE_W) / 2));
  const y0 = Math.round(view.y + Math.max(0, (view.height - height) / 2));
  const sx = NODE_W + 2 * GAP, sy = height + 2 * GAP;
  const hits = (x: number, y: number) => taken.some((r) => x < r.x + NODE_W + GAP && x + NODE_W + GAP > r.x && y < r.y + r.h + GAP && y + height + GAP > r.y);
  const inView = (x: number, y: number) => x >= view.x && y >= view.y && x + NODE_W <= view.x + view.width && y + height <= view.y + view.height;
  const around: [number, number][] = [];
  for (let ring = 0; ring <= 2; ring++) for (let dy = -ring; dy <= ring; dy++) for (let dx = -ring; dx <= ring; dx++) if (Math.max(Math.abs(dx), Math.abs(dy)) === ring) around.push([x0 + dx * sx, y0 + dy * sy]);
  const free = around.filter(([x, y]) => !hits(x, y));
  const best = free.find(([x, y]) => inView(x, y)) ?? free[0];
  return best ? { x: best[0], y: best[1] } : { x: x0, y: y0 };
}
