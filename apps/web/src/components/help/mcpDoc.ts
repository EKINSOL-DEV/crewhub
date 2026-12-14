/* CL-423: the Help section on crewhub mcp is read from docs/mcp.md, the ONE source (no second copy that can drift): the sections below are cut out of
   the file by their headings. A heading that is renamed makes `parseMcpDoc` return null, and its test fails. */
import raw from "../../../../../docs/mcp.md?raw";

export interface McpDoc {
  short: string; // "In short": what it is, in two lines
  clients: string[]; // the code blocks under "Client lines": the Claude Code line, then the Codex lines
  key: string; // the first paragraph of "The key": which key it uses
  never: string; // the first paragraph of "What it never does"
}

function section(doc: string, heading: string): string | null {
  const lines = doc.split("\n");
  const at = lines.findIndex((l) => l.trim() === `## ${heading}`);
  if (at < 0) return null;
  const end = lines.findIndex((l, i) => i > at && l.startsWith("## "));
  return lines.slice(at + 1, end < 0 ? undefined : end).join("\n").trim();
}
const firstParagraph = (text: string) => text.split(/\n\s*\n/)[0]?.replace(/\s*\n\s*/g, " ").trim() ?? "";

export function parseMcpDoc(doc: string = raw): McpDoc | null {
  const short = section(doc, "In short");
  const clients = section(doc, "Client lines");
  const key = section(doc, "The key");
  const never = section(doc, "What it never does");
  if (short === null || clients === null || key === null || never === null) return null;
  const blocks = [...clients.matchAll(/```[^\n]*\n([\s\S]*?)```/g)].map((m) => (m[1] ?? "").trim()).filter((b) => b !== "");
  const out = { short: firstParagraph(short).replace(/\.\s+(?=\S)/g, ". "), clients: blocks, key: firstParagraph(key), never: firstParagraph(never) };
  return out.short !== "" && out.clients.length > 0 && out.key !== "" && out.never !== "" ? out : null;
}
