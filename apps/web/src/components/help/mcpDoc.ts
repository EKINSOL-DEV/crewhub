/* CL-423: the Help section on crewhub mcp is read from docs/mcp.md, the ONE source (no second copy that can drift): the sections below are cut out of
   the file by their headings. A heading that is renamed makes `parseMcpDoc` return null, and its test fails. */
import raw from "../../../../../docs/mcp.md?raw";

export interface McpDoc {
  short: string;
  local: string;
  claude: string;
  codex: string;
  shared: string;
  template: string;
  verify: string;
  key: string;
  never: string;
}

function section(doc: string, heading: string): string {
  const lines = doc.split(/\r?\n/);
  const at = lines.findIndex((l) => l.trim() === heading);
  if (at < 0) return "";
  const end = lines.findIndex((l, i) => i > at && /^#{1,6} /.test(l));
  return lines.slice(at + 1, end < 0 ? undefined : end).join("\n").trim();
}

function firstParagraph(text: string): string {
  return text.split(/\n\s*\n|```/, 1)[0].replace(/\s*\n\s*/g, " ").trim();
}

// Scope each copy action to one example of its language under the intended heading.
function example(text: string, language: "sh" | "toml"): string {
  const blocks = [...text.matchAll(/^```(\w+)\n([\s\S]*?)^```$/gm)].filter((m) => m[1] === language);
  return blocks.length === 1 ? blocks[0][2].trim() : "";
}

export function parseMcpDoc(doc: string = raw): McpDoc | null {
  const local = section(doc, "## Client lines");
  const shared = section(doc, "## Mac client with a shared stack");
  const out = {
    short: firstParagraph(section(doc, "## In short")),
    local: firstParagraph(local),
    claude: example(local, "sh"),
    codex: example(local, "toml"),
    shared: firstParagraph(shared),
    template: example(shared, "toml"),
    verify: firstParagraph(section(doc, "### Verify the connection with reads")),
    key: firstParagraph(section(doc, "## The key")),
    never: firstParagraph(section(doc, "## What it never does")),
  };
  return Object.values(out).every(Boolean) ? out : null;
}
