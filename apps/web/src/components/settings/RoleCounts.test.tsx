/* The days on Log, as an admin reads them. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { RoleCountRow, RoleCountsResponse } from "../../api/types.generated";
import { RoleCounts } from "./RoleCounts";

const get = vi.fn<(path: string) => Promise<unknown>>();
vi.mock("../../api/client", async (orig) => ({ ...((await orig()) as object), api: { get: (path: string) => get(path) } }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

const row = (more: Partial<RoleCountRow>): RoleCountRow => ({ project: "Alpha", action: "Create a ticket", account: "Helper", roles: [], allowed: false, fault: false, apart: null, tie: null, almost: null, times: 3, ...more });
const day = (name: string, state: RoleCountsResponse["days"][number]["state"], why: string | null = null) => ({ day: name, state, why, questions: 200, refused: 3, tied: 1, faults: 0 });
const said: RoleCountsResponse = {
  since: "2026-03-01T10:00:00Z", counting: true, unreadable: false, good: 1, needed: 1, enough: 150,
  days: [day("2026-03-05", "running"), day("2026-03-04", "counts"), day("2026-03-03", "quiet"), day("2026-03-02", "broken", "switch"), day("2026-03-01", "before")],
  refused: [row({ almost: "left" })], tied: [row({ tie: "assignee", allowed: true })], apart: [row({ apart: "lead: its own", allowed: true, roles: ["planner"] })],
  rolesNotSeen: ["reviewer"], actionsNotSeen: ["Archive a ticket"],
};
const open = (more: Partial<RoleCountsResponse> = {}) => {
  get.mockResolvedValue({ ...said, ...more });
  render(<QueryClientProvider client={new QueryClient()}><RoleCounts /></QueryClientProvider>);
};

it("says which days count, why one does not, who would lose something and what was not seen", async () => {
  open();
  const card = await screen.findByTestId("role-counts");
  expect(card).toHaveTextContent("The roles need one day that counts. It is there.");
  const results = within(screen.getByRole("table", { name: "Day by day" })).getAllByRole("row").slice(1).map((r) => within(r).getAllByRole("cell").at(-1)!.textContent);
  expect(results).toEqual(["Not over yet", "Counts", "Skipped: too few questions", "Does not count: crewhub could not read whether the project roles are on."]);
  expect(screen.getByRole("table", { name: "What the roles would refuse (1)", hidden: true })).toHaveTextContent("HelperAlphaCreate a ticketNo roleWhoever asked it can no longer work in this project.3");
  expect(card).toHaveTextContent("The ticket was assigned to it.");
  expect(card).toHaveTextContent("Made an agent that it manages the lead of a project. The roles would let it.");
  expect(card).toHaveTextContent("Roles that nobody used: Reviewer.");
  expect(card).toHaveTextContent("Actions that nobody did: Archive a ticket.");
  expect(screen.queryByRole("alert")).toBeNull();
});

it("a reason of the record of changes has its words, one that is new says something, and a counter that stopped is said", async () => {
  open({ counting: false, days: [day("2026-03-04", "broken", "journal_hole"), day("2026-03-03", "broken", "something_new")] });
  expect(await screen.findByRole("alert")).toHaveTextContent("crewhub is not counting now");
  expect(screen.getByTestId("role-counts")).toHaveTextContent("Does not count: crewhub was stopped for more than ten minutes.");
  expect(screen.getByTestId("role-counts")).toHaveTextContent("Does not count: something was missed.");
});

it("shows nothing when the roles do not stand on Log", async () => {
  open({ since: null });
  await waitFor(() => expect(get).toHaveBeenCalledWith("/api/permissions/role-counts"));
  await new Promise((done) => setTimeout(done));
  expect(screen.queryByTestId("role-counts")).toBeNull();
});
