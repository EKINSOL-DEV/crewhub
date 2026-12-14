/* CL-423: the Help section reads docs/mcp.md; renaming a heading there must fail here, not silently empty the section. */
import { expect, it } from "vitest";
import { parseMcpDoc } from "./mcpDoc";

it("finds every part of the section in the real docs/mcp.md", () => {
  const doc = parseMcpDoc();
  expect(doc).not.toBeNull();
  expect(doc?.clients[0]).toBe("claude mcp add crewhub -- crewhub mcp");
  expect(doc?.clients[1]).toContain('args = ["mcp"]'); // the Codex line
  expect(doc?.key).toContain("agent-<name>.key");
  expect(doc?.never).toContain("Done");
  expect(doc?.never).toContain("keys");
  expect(parseMcpDoc("## In short\n\nx\n")).toBeNull(); // a doc without the other headings is not half shown
});
