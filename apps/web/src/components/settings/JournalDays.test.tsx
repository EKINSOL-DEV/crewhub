/* The count of watched days stands in Settings, says that nothing is asked, and names why it stopped. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock("../../api/client", async (orig) => ({ ...((await orig()) as object), api: { get: (url: string) => get(url) } }));
vi.mock("../../api/session", () => ({ useAuthed: () => true }));

import { JournalDays } from "./JournalDays";

afterEach(cleanup);

it("an admin sees which days count for the roles, with the set-up number apart", async () => {
  const days = { good: 0, needed: 1, uncovered: 3, setup: 2, last: "2026-12-27", stopped: "2026-12-23", why: "went_on", differs: null, tooSlow: true, enough: false };
  get.mockResolvedValue({ writeJournal: { state: "on", unknown: ["gone.word"], days } });
  render(<QueryClientProvider client={new QueryClient()}><JournalDays /></QueryClientProvider>);
  const says = (await screen.findByTestId("journal-days")).textContent;
  for (const words of [
    "Project roles: full days watched 0, needed 1",
    "Until then, nothing is asked from you.",
    "has watched: 0. The roles need 1.",
    "Still needed: 1 more.",
    "on the days that count: 3. The roles need 0.",
    "A day without any change is skipped. A day that does not count starts the count again.",
    "First the unknown actions on the dashboard must be gone",
    "counted as set-up, without a person: 2.",
    "work went on after the last clean stop without being watched",
    "does not prove",
    "crewhub does not notice when only a password or a key was replaced while it was stopped.",
  ]) expect(says).toContain(words);
  expect(says).not.toContain("too slow to compare"); /* asks for something, so it stands on the dashboard */
});

it("shows nothing when there is no count, as once the roles are on", async () => {
  get.mockResolvedValue({ writeJournal: { state: "on", days: null } });
  const { container } = render(<QueryClientProvider client={new QueryClient()}><JournalDays /></QueryClientProvider>);
  await vi.waitFor(() => expect(get).toHaveBeenCalled());
  expect(container.textContent).toBe("");
});
