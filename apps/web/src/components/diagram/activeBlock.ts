/* The mermaid code block the caret is in (CL-122 M2): its text, or null when the caret is anywhere else. Pure, so the editor can ask on every transaction. */
import type { Editor } from "@tiptap/react";

export const MERMAID = "mermaid";

export function activeMermaidBlock(editor: Editor): { source: string; pos: number } | null {
  const { $from } = editor.state.selection;
  for (let depth = $from.depth; depth > 0; depth--) {
    const node = $from.node(depth);
    if (node.type.name === "codeBlock") return node.attrs.language === MERMAID ? { source: node.textContent, pos: $from.before(depth) } : null;
  }
  return null;
}

export const activeMermaidSource = (editor: Editor): string | null => activeMermaidBlock(editor)?.source ?? null;
