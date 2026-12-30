/* An admin sees on the dashboard that the record of changes stopped, and where. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock("../../api/client", async (orig) => ({ ...((await orig()) as object), api: { get: (url: string) => get(url) } }));
vi.mock("../../api/session", () => ({ useAuthed: () => true }));
vi.mock("../board/queries", () => ({ useProjectsAuthed: () => ({ data: undefined }) }));

import { StalledList } from "./StalledList";

afterEach(cleanup);

it("says that the record of changes stopped after a fault", async () => {
  const since = new Date().toISOString();
  get.mockImplementation((url: string) =>
    Promise.resolve(url === "/api/health" ? { writeJournal: { state: "failed", since, table: "agent_keys" } } : { mode: "observe", stopped: false, monitoring: "ok", lastError: null, open: [] }));
  render(<QueryClientProvider client={new QueryClient()}><StalledList enabled /></QueryClientProvider>);
  const line = await screen.findByTestId("journal-failed");
  expect(line.textContent).toMatch(/^The record of changes stopped today at .* at a change of agent_keys\. Changes are still saved\./);
  expect(screen.queryByText("Nothing needs attention.")).toBeNull();
});

it("says that the project roles cannot be read, and what that does", async () => {
  for (const [position, words] of [["on", "Admins can still work; others are refused."], ["log", "Nothing is refused for that now."], ["unreadable", " crewhub cannot read whether the project roles are on. Admins can still work; others are refused."]]) {
    get.mockImplementation((url: string) =>
      Promise.resolve(url === "/api/health" ? { rolesUnreadable: { since: new Date().toISOString(), position } } : { mode: "observe", stopped: false, monitoring: "ok", lastError: null, open: [] }));
    render(<QueryClientProvider client={new QueryClient()}><StalledList enabled /></QueryClientProvider>);
    const line = (await screen.findByTestId("roles-unreadable")).textContent;
    expect(line).toMatch(position === "unreadable" ? /^Since today at .* crewhub cannot/ : /^The project roles cannot be read since today at .*\. /);
    expect(line).toContain(words);
    expect(screen.queryByText("Nothing needs attention.")).toBeNull();
    cleanup();
  }
});

it.each([
  [{ state: "failed", table: "agent_keys", shape: false }, "journal-failed", "Restart crewhub to start it again."],
  [{ state: "failed", table: null, shape: false }, "journal-failed", "Restart crewhub to start it again."],
  [{ state: "failed", table: "tickets", shape: true }, "journal-failed", "expects (table tickets). Changes are still saved. A restart does not help. Check that"],
  [{ state: "on", unwatched: 1 }, "journal-unwatched", "Update the plugin. The log names it."],
  [{ state: "on", unwatched: 2 }, "journal-unwatched", "does not watch 2 tables of plugins"],
])("says whether a restart helps: %o", async (journal, place, says) => {
  get.mockImplementation((url: string) =>
    Promise.resolve(url === "/api/health" ? { writeJournal: { since: new Date().toISOString(), ...journal } } : { mode: "observe", stopped: false, monitoring: "ok", lastError: null, open: [] }));
  render(<QueryClientProvider client={new QueryClient()}><StalledList enabled /></QueryClientProvider>);
  const said = (await screen.findByTestId(place)).textContent ?? "";
  expect(said).toContain(says);
  expect(said.includes("Restart crewhub")).not.toBe(said.includes("A restart does not help."));
});

it("names an action of a plugin that crewhub does not know", async () => {
  get.mockImplementation((url: string) =>
    Promise.resolve(url === "/api/health" ? { writeJournal: { state: "on", unknown: ["gone.word (crewhub_plugin_some_plugin)"] } } : { mode: "observe", stopped: false, monitoring: "ok", lastError: null, open: [] }));
  render(<QueryClientProvider client={new QueryClient()}><StalledList enabled /></QueryClientProvider>);
  expect((await screen.findByTestId("journal-unknown")).textContent).toContain("does not know: gone.word (crewhub_plugin_some_plugin). A plugin probably");
});

it("keeps the count for the roles off the dashboard, and says what does ask for something", async () => {
  const days = { good: 0, needed: 1, uncovered: 3, setup: 2, last: "2026-12-27", stopped: "2026-12-23", why: "went_on", differs: null, tooSlow: false, enough: false };
  const show = (more: object) => {
    get.mockImplementation((url: string) =>
      Promise.resolve(url === "/api/health" ? { writeJournal: { state: "on", days: { ...days, ...more } } } : { mode: "observe", stopped: false, monitoring: "ok", lastError: null, open: [] }));
    return render(<QueryClientProvider client={new QueryClient()}><StalledList enabled /></QueryClientProvider>);
  };
  const quiet = show({});
  await waitFor(() => expect(get).toHaveBeenCalledWith("/api/health"));
  expect(await screen.findByText("Nothing needs attention.")).toBeTruthy();
  expect(quiet.container.textContent).not.toMatch(/[Ff]ull days|record of changes/);
  quiet.unmount();
  for (const [more, words] of [[{ differs: "2026-12-22" }, /something else than this crewhub wrote/], [{ tooSlow: true }, /too slow to compare the data\. Restart crewhub less often/]] as const) {
    const view = show(more);
    expect(await screen.findByText(words)).toBeTruthy();
    expect(screen.queryByText("Nothing needs attention.")).toBeNull();
    view.unmount();
  }
});
