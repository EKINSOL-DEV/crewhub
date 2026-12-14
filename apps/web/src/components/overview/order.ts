/* The Overview's In progress list: oldest start first. A ticket's start is when it last entered In progress, which is
   its card's `statusChangedAt` (a reorder inside the column or an edit does not move it); `updatedAt` stands in for a
   card that does not carry it. Equal starts keep the ticket number order. */
import type { TicketCard } from "../../api/types";

type Startable = Pick<TicketCard, "key" | "statusChangedAt" | "updatedAt">;

const startOf = (c: Startable) => Date.parse(c.statusChangedAt ?? c.updatedAt) || 0;
const number = (key: string) => Number(key.split("-").pop()) || 0;

export function startOrder<C extends Startable>(cards: readonly C[]): C[] {
  return [...cards].sort((a, b) => startOf(a) - startOf(b) || number(a.key) - number(b.key) || a.key.localeCompare(b.key));
}

/** Who wrote a status line and what it says. A worker's line comes with `agent` = the lead and the text
    `<worker>: <line>`: the worker is the author and the rest is the line. */
export function lineParts(line: { agent: { displayName: string }; text: string; worker?: string | null }): { by: string; text: string } {
  const prefix = line.worker ? `${line.worker}: ` : "";
  return line.worker && line.text.startsWith(prefix)
    ? { by: line.worker, text: line.text.slice(prefix.length) }
    : { by: line.worker ?? line.agent.displayName, text: line.text };
}
