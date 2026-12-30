/* A text of the editor as plain words, for a place where it can only be copied. A link keeps its address, a list its marks; the other formatting goes. */
interface PlainNode {
  type?: string;
  text?: string;
  attrs?: Record<string, unknown>;
  marks?: { type: string; attrs?: Record<string, unknown> }[];
  content?: PlainNode[];
}

const INLINE_PARENTS = new Set(["paragraph", "heading", "codeBlock"]);

function words(node: PlainNode): string {
  if (typeof node.text === "string") {
    const href = node.marks?.find((m) => m.type === "link")?.attrs?.href;
    return typeof href === "string" && href !== node.text ? `${node.text} (${href})` : node.text;
  }
  if (node.type === "hardBreak") return "\n";
  if (node.type === "horizontalRule") return "---";
  const kids = node.content ?? [];
  if (node.type === "bulletList") return kids.map((k) => `- ${words(k)}`).join("\n");
  if (node.type === "orderedList") return kids.map((k, i) => `${(Number(node.attrs?.start) || 1) + i}. ${words(k)}`).join("\n");
  if (node.type === "taskList") return kids.map((k) => `[${k.attrs?.checked === true ? "x" : " "}] ${words(k)}`).join("\n");
  return kids.map(words).join(INLINE_PARENTS.has(node.type ?? "") ? "" : node.type === "tableRow" ? "\t" : "\n");
}

export const plainWords = (doc: Record<string, unknown>): string => words(doc as PlainNode);
