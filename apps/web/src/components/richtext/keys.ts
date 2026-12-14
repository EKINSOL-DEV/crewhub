/* A ticket key in a text (CL-114): `CL-79`, or a subtask `CL-111.2`. Only the keys of the projects the app knows count (so `ISO-8601` and
   `UTF-8` stay text), upper case only, never inside a longer word, a path, a URL or a hyphenated tail (`CL-79-fix`), and never `CL-1.2.3`.
   The server's twin is `domain/progress.key_pattern` and the link plugin pattern; `keys.test.ts` pins the same samples. */
export interface KeyRun {
  text: string;
  /** Set on a run that is a ticket key (the canonical upper-case key). */
  key?: string;
}

/** A project's key (`CL`) and a ticket's number part (`-79`, `-111.2`): the two halves of a ticket key, as the server's `ids.TICKET_KEY_RE`. */
const PROJECT_KEY_SOURCE = "[A-Z][A-Z0-9]{1,7}";
const TICKET_NUMBER_SOURCE = "-[1-9][0-9]{0,8}(?:\\.[1-9][0-9]{0,2})?";
/** One whole ticket key, nothing around it (CL-491: the help's in-app explainer road `/t/<KEY>`). */
export const TICKET_KEY = new RegExp(`^${PROJECT_KEY_SOURCE}${TICKET_NUMBER_SOURCE}$`);
const PROJECT_KEY = new RegExp(`^${PROJECT_KEY_SOURCE}$`);

const cache = new Map<string, RegExp>();

function pattern(projectKeys: readonly string[]): RegExp | null {
  const keys = [...new Set(projectKeys.filter((k) => PROJECT_KEY.test(k)))].sort((a, b) => b.length - a.length || a.localeCompare(b));
  if (keys.length === 0) return null;
  const id = keys.join("|");
  let found = cache.get(id);
  if (!found) {
    found = new RegExp(`(?<![A-Za-z0-9_./-])(?:${id})${TICKET_NUMBER_SOURCE}(?![A-Za-z0-9_-]|\\.[0-9])`, "g");
    cache.set(id, found);
  }
  return found;
}

/** Cut `text` into runs; a run with `key` is a ticket key of one of `projectKeys`. No project keys, no links (never a guess). */
export function splitKeys(text: string, projectKeys: readonly string[]): KeyRun[] {
  const re = pattern(projectKeys);
  if (!re || text === "") return [{ text }];
  const runs: KeyRun[] = [];
  let last = 0;
  for (const m of text.matchAll(re)) {
    const at = m.index ?? 0;
    if (at > last) runs.push({ text: text.slice(last, at) });
    runs.push({ text: m[0], key: m[0] });
    last = at + m[0].length;
  }
  if (last < text.length) runs.push({ text: text.slice(last) });
  return runs.length > 0 ? runs : [{ text }];
}

/** Every distinct key in `text`, for a caller that wants to ask about them together. */
export const keysIn = (text: string, projectKeys: readonly string[]): string[] => [...new Set(splitKeys(text, projectKeys).flatMap((r) => (r.key ? [r.key] : [])))];
