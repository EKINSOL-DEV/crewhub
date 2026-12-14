/* What a person types in a ticket picker (CL-44 T68), and the order of the answer. Three spellings:
   a key (`CL-12`, `cl-12`), a bare number (`12`, `#12`: the current project's key is put in front) and words of a title. */

export type TicketQuery =
  | { kind: "key"; key: string; q: string }
  /** The server finds the tickets that hold every word of `q`, in any order, in their title, text or key. */
  | { kind: "text"; words: string[]; q: string };

const KEY = /^([a-z][a-z0-9]{0,9})-(\d{1,9})$/i;
const NUMBER = /^#?(\d{1,9})$/;

/** Null when there is nothing to search on. `projectKey` is the key of the project the picker stands in ("CL"). */
export function parseTicketQuery(text: string, projectKey: string): TicketQuery | null {
  const clean = text.trim().replace(/\s+/g, " ");
  if (!clean) return null;
  const key = KEY.exec(clean);
  if (key) return asKey(key[1], key[2]);
  const number = NUMBER.exec(clean);
  if (number && projectKey) return asKey(projectKey, number[1]);
  return { kind: "text", words: clean.toLowerCase().split(" "), q: clean };
}

function asKey(project: string, number: string): TicketQuery {
  const key = `${project.toUpperCase()}-${Number(number)}`;
  return { kind: "key", key, q: key };
}

interface Row {
  id: string;
  key: string;
  title: string;
}

const numberOf = (key: string) => Number(key.slice(key.lastIndexOf("-") + 1));

/** The rows a picker shows for `query`, best first, each ticket once and none of `exclude` (ticket ids or keys).
    No query (the picker lists without a text): the server's order. A key: that ticket, then the keys that start with it (CL-12, CL-120, CL-121) by number, then tickets that only mention it.
    Words: the tickets that hold every word in their key or title, then the ones that hold some only in their text; each
    group in the server's order (newest update first). */
export function rankTickets<T extends Row>(rows: T[], query: TicketQuery | null, exclude: readonly string[] = []): T[] {
  const seen = new Set(exclude);
  const once = rows.filter((r) => {
    if (seen.has(r.id) || seen.has(r.key)) return false;
    seen.add(r.id);
    return true;
  });
  if (query === null) return once;
  if (query.kind === "text") {
    const named = (r: T) => query.words.every((w) => `${r.key} ${r.title}`.toLowerCase().includes(w));
    return [...once.filter(named), ...once.filter((r) => !named(r))];
  }
  const rank = (r: T) => (r.key === query.key ? 0 : r.key.startsWith(query.key) ? 1 : 2);
  return once
    .map((r, i) => ({ r, i, rank: rank(r) }))
    .sort((a, b) => a.rank - b.rank || (a.rank === 1 ? numberOf(a.r.key) - numberOf(b.r.key) : 0) || a.i - b.i)
    .map((x) => x.r);
}
