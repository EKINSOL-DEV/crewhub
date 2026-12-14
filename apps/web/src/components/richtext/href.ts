/* The server's HREF_RE (fullmatch) and cap: a link that fails it would fail the whole save. Kept apart from
   profiles.ts (which pulls in the editor) so the read-only view can use it without the editor bundle. */
import { HREF_FLAGS, HREF_SOURCE, MAX_HREF } from "./sanitiser.generated";

const HREF_RE = new RegExp(`^(?:${HREF_SOURCE})$`, HREF_FLAGS); // generated from the server's HREF_RE (sanitiser.generated.ts)
export { MAX_HREF };
export const isValidHref = (href: unknown): href is string => typeof href === "string" && href.length <= MAX_HREF && HREF_RE.test(href);

/* Bare http(s) URLs in plain text (the server's `split_urls`, services/api/.../richtext/markdown_in.py). */
const URL_RE = /https?:\/\/[^\s<>[\]"]+/gi;
const TRAILING = ".,;:!?";

export interface TextRun {
  text: string;
  href?: string;
}

/** Drop trailing `.,;:!?` and every `)` with no `(` before it. One pass (counted once, an end index walks back),
    so a run of 200k `)` stays linear. */
function trimUrl(url: string): string {
  let opens = 0;
  let closes = 0;
  for (const ch of url) {
    if (ch === "(") opens++;
    else if (ch === ")") closes++;
  }
  let end = url.length;
  while (end > 0) {
    const last = url[end - 1];
    if (TRAILING.includes(last)) end--;
    else if (last === ")" && closes > opens) {
      closes--;
      end--;
    } else break;
  }
  return url.slice(0, end);
}

/** Cut `text` into runs; `href` is set on a bare URL that passes `isValidHref`. Trailing `.,;:!?` and a `)`
    with no `(` before it in the URL stay outside the link. Text only: callers build nodes from the runs. */
export function linkify(text: string): TextRun[] {
  const runs: TextRun[] = [];
  let pos = 0;
  for (const match of text.matchAll(URL_RE)) {
    const url = trimUrl(match[0]);
    if (!isValidHref(url) || url.split("://")[1] === "") continue;
    const start = match.index ?? 0;
    if (start > pos) runs.push({ text: text.slice(pos, start) });
    runs.push({ text: url, href: url });
    pos = start + url.length;
  }
  if (pos < text.length) runs.push({ text: text.slice(pos) });
  return runs;
}
