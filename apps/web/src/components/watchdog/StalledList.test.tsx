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
