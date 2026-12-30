/* CL-491 (A2) step 2: with no explainer link set at build time the help dialog renders NO link and no footer (no empty bar, no dead link);
   with an https address or an in-app ticket road it renders the link, as before. */
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

vi.mock("../../i18n", async () => {
  const dict = (await import("../../i18n/en/shortcuts")).default as Record<string, string>;
  return { useT: () => ({ t: (k: string) => dict[k] ?? k }) };
});

import { HelpDialog } from "./HelpDialog";
import { McpHelp } from "./McpHelp";
import { parseMcpDoc } from "./mcpDoc";

afterEach(cleanup);

it("keeps local commands separate from the shared Mac template and its verification steps", () => {
  render(<McpHelp />);
  const doc = parseMcpDoc();
  expect(screen.getByLabelText("Claude Code command")).toHaveValue(doc?.claude);
  expect(screen.getByLabelText("Codex configuration")).toHaveValue(doc?.codex);
  expect(screen.getByLabelText("Codex template for the shared instance")).toHaveValue(doc?.template);
  const help = screen.getByTestId("help-mcp");
  expect(help).toHaveTextContent("only when crewhub runs on the same machine");
  expect(help).toHaveTextContent("Replace the placeholder");
  expect(help).toHaveTextContent("Check the agent with me and a known shared ticket with show_ticket");
});

function dialog(target: Parameters<typeof HelpDialog>[0]["target"]) {
  render(<MemoryRouter><HelpDialog open={false} onClose={() => {}} target={target} /></MemoryRouter>);
  return screen.getByTestId("help-dialog");
}

it("shows no explainer link and no footer when none is set, and the link as before when one is", () => {
  const none = dialog(null);
  expect(screen.queryByTestId("help-video")).toBeNull();
  expect(none.querySelector("footer")).toBeNull();
  cleanup();
  const linked = dialog({ kind: "ticket", to: "/t/AB-12" });
  expect(screen.getByTestId("help-video").getAttribute("href")).toBe("/t/AB-12");
  expect(linked.querySelector("footer")).not.toBeNull(); // the selector above finds a footer when there is one
  cleanup();
  dialog({ kind: "external", href: "https://example.invalid/video" });
  expect(screen.getByTestId("help-video").getAttribute("href")).toBe("https://example.invalid/video");
});
