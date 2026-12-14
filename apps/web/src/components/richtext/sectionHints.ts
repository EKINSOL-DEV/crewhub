/* CL-293: a template's hint is a line of help under its heading ("The why: background, research, dependencies."). It is drawn by a decoration on the empty
   paragraph of the first bullet under that heading (`data-hint`, shown by CSS), so it is never part of the document and never stored in a ticket. The hints may arrive
   after the editor is built: the plugin reads them through `read()` on every draw. */
import { Extension } from "@tiptap/core";
import { Plugin } from "@tiptap/pm/state";
import { Decoration, DecorationSet } from "@tiptap/pm/view";

export const sectionHintsExtension = (read: () => Record<string, string> | undefined) =>
  Extension.create({
    name: "sectionHints",
    addProseMirrorPlugins() {
      return [
        new Plugin({
          props: {
            decorations(state) {
              const hints = read();
              if (!hints || Object.keys(hints).length === 0) return null;
              const found: Decoration[] = [];
              let hint: string | null = null;
              state.doc.forEach((node, offset) => {
                if (node.type.name === "heading") hint = hints[node.textContent] ?? null;
                else if (node.type.name === "bulletList" && hint) {
                  const line = node.firstChild?.firstChild; // the first bullet's paragraph
                  if (line && line.type.name === "paragraph" && line.content.size === 0) found.push(Decoration.node(offset + 2, offset + 2 + line.nodeSize, { "data-hint": hint }));
                  hint = null;
                } else hint = null;
              });
              return found.length > 0 ? DecorationSet.create(state.doc, found) : null;
            },
          },
        }),
      ];
    },
  });
