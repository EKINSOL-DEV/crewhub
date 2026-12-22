/* CL-423: the Help section reads docs/mcp.md; renaming a heading there must fail here, not silently empty the section. */
import { expect, it } from "vitest";
import raw from "../../../../../docs/mcp.md?raw";
import { parseMcpDoc } from "./mcpDoc";

it("finds every part of the section in the real docs/mcp.md", () => {
  const doc = parseMcpDoc();
  expect(doc).not.toBeNull();
  expect(doc?.local).toContain("same machine");
  expect(doc?.local).toContain("`CREWHUB_AGENT`");
  expect(doc?.claude).toBe("claude mcp add crewhub -- crewhub mcp");
  expect(doc?.codex).toBe('[mcp_servers.crewhub]\ncommand = "crewhub"\nargs = ["mcp"]');
  expect(doc?.shared).toContain("Keep agent credentials on the shared machine");
  expect(doc?.shared).toContain("Replace the placeholder");
  expect(doc?.template).toBe('[mcp_servers.crewhub_shared]\ncommand = "operator-provided-stdio-command"');
  expect(doc?.verify).toContain("`me`");
  expect(doc?.verify).toContain("`show_ticket`");
  expect(doc?.key).toContain("agent-<name>.key");
  expect(doc?.never).toContain("Done");
  expect(doc?.never).toContain("keys");
  expect(parseMcpDoc("## In short\n\nx\n")).toBeNull(); // a doc without the other headings is not half shown
});

it("withholds ambiguous examples and ignores code in unrelated subsections", () => {
  expect(parseMcpDoc(raw.replace("## Mac client with a shared stack", "## Other"))).toBeNull();
  const marker = "### Transport requirements";
  const extra = '```toml\ncommand = "other"\n```';
  expect(parseMcpDoc(raw.replace(marker, `${extra}\n\n${marker}`))).toBeNull();
  expect(parseMcpDoc(raw.replace(marker, `${marker}\n\n${extra}`))).toEqual(parseMcpDoc());
});
