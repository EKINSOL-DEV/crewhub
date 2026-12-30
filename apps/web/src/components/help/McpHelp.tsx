/* CL-423: "Use crewhub from Claude Code or Codex (MCP)" in the Help dialog. The words come from docs/mcp.md (`parseMcpDoc`, one source); only the
   title and the labels are strings of the app. A Card's section with the kit's code Field (copy button). Nothing is shown when the doc cannot be read. */
import type { ReactNode } from "react";
import { useT } from "../../i18n";
import { Field } from "../primitives";
import { parseMcpDoc } from "./mcpDoc";

const DOC = parseMcpDoc();

/** `code` in backticks becomes <code>; no other markup of the doc is rendered. */
function inline(text: string): ReactNode[] {
  return text.split("`").map((part, i) => (i % 2 === 1 ? <code key={i}>{part}</code> : part));
}

export function McpHelp() {
  const { t } = useT();
  if (DOC === null) return null;
  const copy = { copyLabel: t("help.mcp.copy"), copiedText: t("help.mcp.copied"), refusedText: t("help.mcp.refused") };
  return (
    <section className="help-group" aria-labelledby="help-group-mcp" data-testid="help-mcp">
      <h3 className="help-group-title" id="help-group-mcp">{t("help.mcp.title")}</h3>
      <p className="help-mcp-text">{inline(DOC.short)}</p>
      <h4 className="help-mcp-heading">{t("help.mcp.local")}</h4>
      <p className="help-mcp-text">{inline(DOC.local)}</p>
      <Field control="code" id="help-mcp-0" label={t("help.mcp.claude")} value={DOC.claude} {...copy} />
      <Field control="code" id="help-mcp-1" label={t("help.mcp.codex")} value={DOC.codex} {...copy} />
      <h4 className="help-mcp-heading">{t("help.mcp.shared")}</h4>
      <p className="help-mcp-text">{inline(DOC.shared)}</p>
      <Field control="code" id="help-mcp-shared" label={t("help.mcp.template")} value={DOC.template} {...copy} />
      <p className="help-mcp-text">{inline(DOC.verify)}</p>
      <p className="help-mcp-text"><strong>{t("help.mcp.key")}</strong> {inline(DOC.key)}</p>
      <p className="help-mcp-text"><strong>{t("help.mcp.never")}</strong> {inline(DOC.never)}</p>
    </section>
  );
}
