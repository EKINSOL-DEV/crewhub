/** The whole text for who decides about a request: what would stay invisible is shown as a code. */
import { createContext, useContext, type ReactNode } from "react";
import type { IntakeRequestOut } from "../api/types";
import { useT } from "../i18n";

/** On for who decides. A requester reads the text as it was typed. */
export const WholeText = createContext(false);

// In this order: an ordinary emoji (its joiners and selectors belong to it), a run of characters
// that show nothing, and a long blank stretch, below which a reader would not look.
const PARTS = /\p{Extended_Pictographic}\p{Emoji_Modifier}?\uFE0F?(?:\u200D\p{Extended_Pictographic}\p{Emoji_Modifier}?\uFE0F?)*|[0-9#*]\uFE0F\u20E3|(?<unseen>(?:(?![\n\t \u00A0\u202F])[\p{C}\p{Z}\p{Default_Ignorable_Code_Point}\u2800])+)|(?<blank>[ \t\n]{6,})/gu;
const EMPTY_LINES = 5;
const SPACES = 40;

type Part = string | { unseen: string[] } | { lines: number } | { spaces: number };

export function parts(text: string): Part[] {
  const plain = text.replace(/\r\n/g, "\n");
  const found: Part[] = [];
  let from = 0;
  for (const match of plain.matchAll(PARTS)) {
    const { unseen, blank } = match.groups ?? {};
    const lines = blank ? blank.split("\n").length - 2 : 0;
    const part: Part | null = unseen ? { unseen: Array.from(unseen) }
      : lines >= EMPTY_LINES ? { lines } : blank && blank.length >= SPACES ? { spaces: blank.length } : null;
    if (!part) continue;
    found.push(plain.slice(from, match.index), part);
    from = match.index + match[0].length;
  }
  return [...found, plain.slice(from)].filter((part) => part !== "");
}

/** `U+200B ×3 U+202E`. A tag character carries an ordinary letter, which is named with it. */
function codes(unseen: string[]) {
  const runs: { code: string; times: number }[] = [];
  for (const char of unseen) {
    const point = char.codePointAt(0) ?? 0;
    const letter = point > 0xe0020 && point < 0xe007f ? ` (${String.fromCharCode(point - 0xe0000)})` : "";
    const code = "U+" + point.toString(16).toUpperCase().padStart(4, "0") + letter;
    const last = runs.at(-1);
    if (last?.code === code) last.times += 1;
    else runs.push({ code, times: 1 });
  }
  return runs.map(({ code, times }) => (times > 1 ? `${code} ×${times}` : code)).join(" ");
}

export function Text({ children }: { children: string }): ReactNode {
  const { t } = useT();
  if (!useContext(WholeText)) return children;
  return parts(children).map((part, i) => typeof part === "string" ? part
    : "unseen" in part ? <code key={i} className="intake-unseen">{codes(part.unseen)}</code>
      : <code key={i} className="intake-unseen">{"\n"}{"lines" in part ? t("intake.emptyLines", { n: part.lines }) : t("intake.spaces", { n: part.spaces })}{"\n"}</code>);
}

/** One line above the request: how much of it, its title, its messages and its file names, shows nothing. */
export function Unseen({ row }: { row: IntakeRequestOut }) {
  const { t } = useT();
  const said = [{ body: row.body, files: row.files }, ...row.messages, ...(row.ticket?.followups ?? [])];
  const texts = [row.view.title, ...said.flatMap((one) => [one.body, ...one.files.map((file) => file.filename)])];
  const n = texts.flatMap(parts).reduce((sum, part) => sum + (typeof part === "object" && "unseen" in part ? part.unseen.length : 0), 0);
  return n > 0 && <p role="note"><strong>{t("intake.unseen", { n })}</strong></p>;
}
