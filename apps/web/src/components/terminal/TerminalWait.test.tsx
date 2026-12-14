/* CL-532 slice G: the View terminal button belongs to the message's AUTHOR: it opens that agent's view and no other, shows only for an agent author whose terminal can be opened, and only on a terminal-wait message. */
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

vi.mock("../../i18n", async () => {
  const dict = (await import("../../i18n/en/terminal")).default as Record<string, string>;
  return { useT: () => ({ t: (k: string) => dict[k] ?? k }) };
});

import { TerminalWait } from "./TerminalWait";

afterEach(cleanup);
const by = (id: string, kind: "agent" | "user" = "agent") => ({ id, kind, displayName: id });

it("opens the view of the message's author, never another agent's, and only where that author's terminal can be opened", () => {
  const opened: { id: string; name: string }[] = [];
  const canOpen = (id: string) => id === "worker-1"; // the owner's AgentOut.terminal of each agent
  const { rerender } = render(<TerminalWait message={{ kind: "terminal_wait", author: by("worker-1") }} canOpen={canOpen} onOpen={(a) => opened.push(a)} />);
  fireEvent.click(screen.getByRole("button", { name: "View terminal" }));
  expect(opened).toEqual([{ id: "worker-1", name: "worker-1" }]); // the AUTHOR, in a chat that may belong to the lead
  rerender(<TerminalWait message={{ kind: "terminal_wait", author: by("worker-2") }} canOpen={canOpen} onOpen={(a) => opened.push(a)} />);
  expect(screen.queryByRole("button")).toBeNull(); // its terminal cannot be opened: the fixed sentence alone
  rerender(<TerminalWait message={{ kind: null, author: by("worker-1") }} canOpen={canOpen} onOpen={(a) => opened.push(a)} />);
  expect(screen.queryByRole("button")).toBeNull(); // an ordinary message
  rerender(<TerminalWait message={{ kind: "terminal_wait", author: by("worker-1", "user") }} canOpen={() => true} onOpen={(a) => opened.push(a)} />);
  expect(screen.queryByRole("button")).toBeNull(); // a person's message never gets the button
  expect(opened).toHaveLength(1);
});
