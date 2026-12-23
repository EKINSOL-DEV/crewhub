/* An admin sees on the dashboard that the record of changes stopped, and where. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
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

it("names an action of a plugin that crewhub does not know", async () => {
  get.mockImplementation((url: string) =>
    Promise.resolve(url === "/api/health" ? { writeJournal: { state: "on", unknown: ["gone.word (crewhub_plugin_some_plugin)"] } } : { mode: "observe", stopped: false, monitoring: "ok", lastError: null, open: [] }));
  render(<QueryClientProvider client={new QueryClient()}><StalledList enabled /></QueryClientProvider>);
  expect((await screen.findByTestId("journal-unknown")).textContent).toContain("does not know: gone.word (crewhub_plugin_some_plugin). A plugin probably");
});

it("an admin sees which days count for the roles, with the set-up number apart", async () => {
  const days = { good: 4, needed: 7, uncovered: 3, setup: 2, last: "2026-12-27", stopped: "2026-12-23", why: "went_on", differs: "2026-12-22", tooSlow: false, enough: false };
  get.mockImplementation((url: string) =>
    Promise.resolve(url === "/api/health" ? { writeJournal: { state: "on", unknown: ["gone.word"], days } } : { mode: "observe", stopped: false, monitoring: "ok", lastError: null, open: [] }));
  render(<QueryClientProvider client={new QueryClient()}><StalledList enabled /></QueryClientProvider>);
  const line = (await screen.findByTestId("journal-days")).textContent;
  expect(line).toContain("watched 4 of the 7 full days");
  expect(line).toContain("Still needed: 3 more.");
  expect(line).toContain("on those days: 3. The roles need 0.A day without any change is skipped. A day that does not count starts the count again.");
  expect(line).toContain("counted as set-up, without a person: 2.");
  expect(line).toContain("work went on after the last clean stop without being watched");
  expect(line).toContain("First the unknown actions above must be gone");
  expect(line).toContain("does not prove");
  expect(line).toContain("crewhub does not notice when only a password or a key was replaced while it was stopped.");
  expect(screen.getByText(/something else than this crewhub wrote/)).toBeTruthy();
});
