/* The code block's language (CL-122 M2): a Menu in the toolbar while the caret is in a code block. Plain text and Mermaid diagram are the two choices;
   a language the block already has (an agent's ```js) is kept and shown as a third, checked row until another is chosen. No syntax highlighting. */
import type { Editor } from "@tiptap/react";
import { useT } from "../../i18n";
import { Menu } from "../primitives";
import { MERMAID } from "../diagram/activeBlock";
import { ToolIcon } from "./ToolIcon";

const PLAIN = "";

export const STARTER = "graph TD\n  A[Start] --> B[Next]";

/** The toolbar's Diagram button: a mermaid block with a starter text and the caret in it; in a mermaid block it turns the block back into text, in another code block it sets the language. */
export function toggleDiagram(editor: Editor) {
  const chain = editor.chain().focus();
  if (editor.isActive("codeBlock", { language: MERMAID })) chain.toggleCodeBlock().run();
  else if (editor.isActive("codeBlock")) chain.updateAttributes("codeBlock", { language: MERMAID }).run();
  else chain.insertContent({ type: "codeBlock", attrs: { language: MERMAID }, content: [{ type: "text", text: STARTER }] }).run();
}

export function CodeLanguageMenu({ editor }: { editor: Editor }) {
  const { t } = useT();
  const language = (editor.getAttributes("codeBlock").language as string | null | undefined) ?? PLAIN;
  const known = language === PLAIN || language === MERMAID;
  const label = (v: string) => (v === PLAIN ? t("editor.lang.plain") : v === MERMAID ? t("editor.lang.mermaid") : v);
  /* Row values are prefixed, so a language that is literally "plain" or "none" is a row of its own and never the Plain text row. */
  const items = [PLAIN, MERMAID, ...(known ? [] : [language])].map((v) => ({ value: v === PLAIN ? "none" : `lang:${v}`, label: label(v), checked: v === language }));
  return (
    <Menu
      name={t("editor.codeLanguage")}
      initialFocus="checked"
      trigger={{
        variant: "ghost",
        label: (
          <>
            <ToolIcon name="codeBlock" />
            <span>{label(language)}</span>
          </>
        ),
        caret: true,
        ariaLabel: `${t("editor.codeLanguage")}: ${label(language)}`,
      }}
      items={items}
      onSelect={(it) => {
        if (!("value" in it) || it.value === undefined || it.checked) return;
        editor.chain().focus().updateAttributes("codeBlock", { language: it.value === "none" ? null : it.value.slice(5) }).run();
      }}
    />
  );
}
