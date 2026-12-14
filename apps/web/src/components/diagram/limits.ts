/* What a diagram's text may be before mermaid sees it (CL-122, security round 1). Mermaid 12 runs regexes over the raw text before its own size
   check, and one of them is quadratic on a text made of blank lines: about 100 000 newlines (it fits the API's limit) freeze the page that opens
   the ticket for seconds. So the text is bounded here, before it is parsed or drawn, by length and by line count; these checks are linear. This file
   has no mermaid in it: the main bundle can refuse a text without loading the library. */
export const MAX_DIAGRAM_CHARS = 20_000;
export const MAX_DIAGRAM_LINES = 500;

export type Refusal = "too_long" | "too_many_lines";

/* Every character mermaid reads as a line break: CR, LF, U+2028, U+2029, VT, FF and NEL (U+0085). */
const OTHER_BREAKS = ["\r", "\u2028", "\u2029", "\u000b", "\u000c", "\u0085"];

/** CRLF and every other line break (CR, U+2028, U+2029, VT, FF, NEL) become LF. Mermaid reads all of them as line ends, so the line bound, the
    front-matter strip and the line scans must see them as such. Linear: a split and a join per kind that is present. */
export function normalizeLineEnds(source: string): string {
  let text = source.includes("\r\n") ? source.split("\r\n").join("\n") : source;
  for (const mark of OTHER_BREAKS) if (text.includes(mark)) text = text.split(mark).join("\n");
  return text;
}

/** Why a text is not drawn, or null. The text is made LF-only first; the bounds count characters and lines by scanning, never by a pattern. */
export function refuse(source: string): Refusal | null {
  const text = normalizeLineEnds(source);
  if (text.length > MAX_DIAGRAM_CHARS) return "too_long";
  let lines = 1;
  for (let i = 0; i < text.length; i++) if (text.charCodeAt(i) === 10 && ++lines > MAX_DIAGRAM_LINES) return "too_many_lines";
  return null;
}

/* Mermaid takes settings from the text itself: `%%{init: ...}%%` directives and a `---` front-matter block with `config:`. They could turn HTML
   labels back on or change fonts and themes, so the text is cleaned of both before it is drawn. Linear per pass: indexOf and a line scan, no pattern.
   Removing one directive can join the pieces around it into another (`%%%{x}%%%{init:{}}%%` leaves `%%{init:{}}%%`), and a front-matter block can be
   followed by another, so the strip repeats until nothing changes; every pass removes something, and the text is already bounded. */
/** The index of the closing `---` line of a front-matter block at the start of the text, or -1. Mermaid's own pattern is anchored at the very start (leading
    spaces and tabs allowed, no blank lines first); this looks past leading blank lines and indents as well, so it is stricter than mermaid today and still right
    if a later version trims the text first. */
function frontMatterEnd(lines: string[]): number {
  const first = lines.findIndex((l) => l.trim() !== "");
  if (first < 0 || lines[first].trim() !== "---") return -1;
  return lines.findIndex((l, i) => i > first && l.trim() === "---");
}

function stripOnce(input: string): string {
  let text = input;
  const front = frontMatterEnd(text.split("\n"));
  if (front > 0) text = text.split("\n").slice(front + 1).join("\n");
  let out = "";
  let at = 0;
  for (;;) {
    const open = text.indexOf("%%{", at);
    if (open < 0) break;
    const close = text.indexOf("}%%", open + 3);
    out += text.slice(at, open);
    if (close < 0) {
      at = text.length;
      break;
    }
    at = close + 3;
  }
  return out + text.slice(at);
}

/** The text with line ends made LF and every directive and front-matter block cut out, until none is left (at most MAX_STRIP_PASSES passes). */
export const MAX_STRIP_PASSES = 64;
export function withoutDirectives(source: string): string {
  let text = normalizeLineEnds(source);
  for (let pass = 0; pass < MAX_STRIP_PASSES; pass++) {
    const next = stripOnce(text);
    if (next === text) break;
    text = next;
  }
  return text;
}

/** True when a directive opener or a front-matter block is still in the text after the strip: a text built to outlast the passes. It is refused, not
    drawn. One check for both kinds of setting, on a text that is already LF-only. */
export function hasSettings(text: string): boolean {
  if (text.includes("%%{")) return true;
  return frontMatterEnd(text.split("\n")) > 0;
}

/** `accTitle:` and `accDescr:` (the one-line forms) of a diagram, for the picture's text alternative. */
export function accessibleText(source: string): { title?: string; descr?: string } {
  const out: { title?: string; descr?: string } = {};
  for (const line of normalizeLineEnds(source).split("\n")) {
    const t = line.trim();
    if (t.startsWith("accTitle:")) out.title = t.slice(9).trim() || undefined;
    else if (t.startsWith("accDescr:") && !t.startsWith("accDescr:{")) out.descr = t.slice(9).trim() || undefined;
  }
  return out;
}
