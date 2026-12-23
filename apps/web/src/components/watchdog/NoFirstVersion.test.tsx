/* An admin sees on the Dashboard which projects have no first version of their roles while the roles are on. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

const { get, who } = vi.hoisted(() => ({ get: vi.fn(), who: { isOwner: true } }));
vi.mock("../../api/client", async (orig) => ({ ...((await orig()) as object), api: { get: (url: string) => get(url) } }));
vi.mock("../../api/session", () => ({ useAuthed: () => true }));
vi.mock("../../state/session", () => ({ useSession: () => who }));
vi.mock("../board/queries", () => ({ useProjectsAuthed: () => ({ data: undefined }) }));
vi.mock("../settings/FirstVersionDialog", () => ({ FirstVersionDialog: ({ slug, onGiven }: { slug: string; onGiven: () => void }) => <button onClick={onGiven}>dialog of {slug}</button> }));

import { StalledList } from "./StalledList";

afterEach(() => { cleanup(); who.isOwner = true; });

function open(n: number, more = 0) {
  const now = { found: n ? { projects: Array.from({ length: n }, (_, i) => ({ slug: `p${i}`, name: `Project ${i}` })), more } : undefined };
  get.mockImplementation(async (url: string) => (url === "/api/health" ? { noFirstVersion: now.found } : { mode: "observe", stopped: false, monitoring: "ok", lastError: null, open: [] }));
  render(<MemoryRouter><QueryClientProvider client={new QueryClient()}><StalledList enabled /></QueryClientProvider></MemoryRouter>);
  return now;
}

it("names the project, and the owner gives the roles there; then the line goes away", async () => {
  const now = open(1);
  expect((await screen.findByTestId("no-first-version")).textContent).toBe(
    "The project roles are on, and this project has no first version of its roles yet: Project 0. Until it has one, only an admin can work in it. Give roles");
  expect(screen.queryByText("Nothing needs attention.")).toBeNull();
  expect(screen.queryByTestId("no-first-version-more")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Give Project 0 the first version of its roles" }));
  now.found = undefined;
  fireEvent.click(screen.getByText("dialog of p0"));
  await waitFor(() => expect(screen.queryByTestId("no-first-version")).toBeNull());
  expect(screen.getByText("Nothing needs attention.")).toBeInTheDocument();
});

it("tells another admin that only the owner can do it", async () => {
  who.isOwner = false;
  open(1);
  expect(await screen.findByTestId("no-first-version")).toHaveTextContent(/only an admin can work in it\. Only the owner can give it one\.$/);
  expect(screen.queryByRole("button")).toBeNull();
});

it.each([
  [1, "And 1 more project without a first version of its roles. See it in Settings."],
  [3, "And 3 more projects without a first version of their roles. See all of them in Settings."],
])("counts the others, %s more, with the way to Settings", async (more, words) => {
  open(5, more);
  expect((await screen.findByTestId("no-first-version-more")).textContent).toBe(words);
  expect(screen.getAllByTestId("no-first-version")).toHaveLength(5);
  expect(screen.getByRole("link")).toHaveAttribute("href", "/settings/features");
});
