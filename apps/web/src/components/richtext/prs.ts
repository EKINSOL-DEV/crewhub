/* A pull request reference in a text (CL-251): `PR 534` or `PR #534` (any number), and a bare `#534` only with TWO or more digits (`point #2` stays text).
   Never inside a longer word, a path, a URL or a hyphenated tail (`foo#12`, `a/b#12`, `#12-fix`), and never `#1.5`. Upper-case `PR` only. This only finds the
   number: the repository comes from the project, never from the text (`TicketKeyLink.tsx`). */
export interface PrRun {
  text: string;
  /** Set on a run that is a pull request reference: its number. */
  pr?: number;
}

const PR_REF = /(?<![A-Za-z0-9_./&#-])(?:PR #?([1-9][0-9]{0,8})|#([1-9][0-9]{1,8}))(?![A-Za-z0-9_-]|\.[0-9])/g;

/** Cut `text` into runs; a run with `pr` is a pull request reference. */
export function splitPrs(text: string): PrRun[] {
  if (text === "") return [{ text }];
  const runs: PrRun[] = [];
  let last = 0;
  for (const m of text.matchAll(PR_REF)) {
    const at = m.index ?? 0;
    if (at > last) runs.push({ text: text.slice(last, at) });
    runs.push({ text: m[0], pr: Number(m[1] ?? m[2]) });
    last = at + m[0].length;
  }
  if (last < text.length) runs.push({ text: text.slice(last) });
  return runs.length > 0 ? runs : [{ text }];
}
