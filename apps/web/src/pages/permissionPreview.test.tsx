import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ApiError } from "../api/client";
import type { FirstFillingRequest, FirstFillingResponse, PermissionChange } from "../api/types";
import PermissionPreview from "./PermissionPreview";

const read = vi.fn();
vi.mock("../api/permissionPreview", async (orig) => ({ ...((await orig()) as object), readPermissionPreview: (...args: unknown[]) => read(...args) }));
const fill = vi.fn<(body: FirstFillingRequest, on: { onSuccess: (done: FirstFillingResponse) => void; onError: (error: Error) => void }) => void>();
vi.mock("../api/firstFilling", () => ({ useFillRoles: () => ({ mutate: fill, isPending: false }) }));
afterEach(cleanup);

it("names a right and a move in words, and says may, may not or that it depends", async () => {
  const row = (id: string, name: string, more: Partial<PermissionChange> = {}): PermissionChange => ({ id, kind: "action", name, summary: `${name}, all of it`, more: false, rule: null, current: "allow", proposed: "deny", delta: "loss", conditional: false, retained: null, remainingDelta: null, ...more });
  const none = { gains: 0, losses: 0, conditional: 0, retained: 0, remainingLosses: 0 };
  const group = { actions: none, transitions: none };
  const move = { kind: "transition" as const, proposed: "conditional" as const };
  read.mockResolvedValue({ basis: "stored", state: "seeded", version: "v", agentWriteBoundary: "on", agentWriteBoundaryRevision: 1, retainAgentWork: false, withoutFirstVersion: [], fillingObstacles: [{ kind: "filled", unreadable: false, projects: [], changed: 0, disabled: 0, archived: 0, sentences: [] }], existing: group, planned: group, fresh: group,
    newActions: [{ id: "intake.ask", name: "Ask the requester", summary: "", more: false }],
    items: [{ project: "design", archived: false, principalId: "mira", enabled: true, roles: ["contributor"], plannedChanges: [], newChanges: [], changes: [row("ticket.close", "Close a ticket", { more: true }),
      row("move:done>review:plain:omitted:same", "Reopen a ticket", { ...move, rule: "move:done>review:open" }), row("create:planned", "Make a ticket", { ...move, rule: "create:planned" }), row("ready", "Mark as ready to put live", { ...move, rule: "ready" })] }] });
  render(<PermissionPreview />);
  fireEvent.click(screen.getByRole("button", { name: "Preview changes" }));
  const table = within(await screen.findByRole("table", { name: "Changes to existing permissions" }));
  const rows = table.getAllByRole("row").slice(1).map((line) => line.textContent);
  expect(rows[0]).toBe("Close a ticketClose a ticket, all of itMayMay not");
  expect(rows[1]).toMatch(/^Done to ReviewStatus move .*MayDepends on the situation$/);
  expect(rows[2]).toMatch(/^Make a ticket directly in Planned/);
  expect(rows[3]).toMatch(/^Mark as ready to put live/);
  expect(screen.getByText(/New, and not part of the comparison above: Ask the requester\./)).toBeInTheDocument();
});

it("reads the comparison again after a change, says so and keeps the reason", async () => {
  const none = { gains: 0, losses: 0, conditional: 0, retained: 0, remainingLosses: 0 };
  const group = { actions: none, transitions: none };
  const shown = { basis: "mapping", state: "unseeded", agentWriteBoundary: "on", agentWriteBoundaryRevision: 1, retainAgentWork: false, withoutFirstVersion: [], fillingObstacles: [], newActions: [], existing: group, planned: group, fresh: group,
    items: [{ project: "design", archived: false, principalId: "mira", enabled: true, roles: ["contributor"], changes: [], plannedChanges: [], newChanges: [] }] };
  read.mockResolvedValueOnce({ ...shown, version: "a" }).mockResolvedValueOnce({ ...shown, version: "b" }).mockResolvedValueOnce({ ...shown, state: "seeded", basis: "stored", version: "c" });
  fill.mockImplementationOnce((_, on) => on.onError(new ApiError(409, "stale", "changed"))).mockImplementationOnce((_, on) => on.onSuccess({ operationId: "op_1", copyName: "before-roles-1.db" }));
  render(<PermissionPreview />);
  fireEvent.click(screen.getByRole("button", { name: "Preview changes" }));
  fireEvent.click(await screen.findByRole("button", { name: "Fill in the roles…" }));
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "we start" } });
  fireEvent.click(screen.getByRole("button", { name: "Fill in the roles", hidden: true }));
  expect(await screen.findByText(/Something changed since you looked/)).toBeInTheDocument();
  expect(screen.queryByTestId("first-filling-dialog")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Fill in the roles…" }));
  expect(screen.getByLabelText("Reason")).toHaveValue("we start");
  fireEvent.click(screen.getByRole("button", { name: "Fill in the roles", hidden: true }));
  expect(await screen.findByText(/All projects have their first roles\. The copy of just before is called before-roles-1\.db/)).toHaveFocus(); // it stands far above the button
  expect(fill.mock.calls.map(([body]) => body.version)).toEqual(["a", "b"]);
  expect(screen.queryByTestId("first-filling")).toBeNull();
});

it("says which project no agent leads, and not to check the access", async () => {
  const sentence = "The project roles cannot be compared, because no agent leads: design.";
  read.mockRejectedValueOnce(new ApiError(409, "conflict", sentence, { reason: "lead_is_no_agent", projects: ["design"] })).mockRejectedValueOnce(new ApiError(409, "conflict", "This access comparison is unavailable"));
  render(<PermissionPreview />);
  fireEvent.click(screen.getByRole("button", { name: "Preview changes" }));
  expect(await screen.findByText(sentence)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Run a fresh preview" }));
  expect(await screen.findByText("The comparison is unavailable. Check your access and try again.")).toBeInTheDocument();
});

it("says that an account that is off, or an archived project, was compared as if it were back", async () => {
  const none = { gains: 0, losses: 0, conditional: 0, retained: 0, remainingLosses: 0 };
  const group = { actions: none, transitions: none };
  const right: PermissionChange = { id: "ticket.close", kind: "action", name: "Close a ticket", summary: "", more: false, rule: null, current: "allow", proposed: "deny", delta: "loss", conditional: false, retained: null, remainingDelta: null };
  const item = (principalId: string | null, enabled: boolean | null, archived: boolean, changes = [right]) => ({ project: "design", archived, principalId, enabled, roles: [], changes, plannedChanges: [], newChanges: [] });
  const shown = { basis: "mapping", state: "unseeded", version: "v", agentWriteBoundary: "on", agentWriteBoundaryRevision: 1, retainAgentWork: false, withoutFirstVersion: [], fillingObstacles: [{ kind: "record", unreadable: true, projects: [] }], newActions: [], existing: group, planned: group, fresh: group,
    items: [item("mira", true, false), item("jo", false, false), item("bea", true, true), item("al", false, true), item("sam", false, false, []), item(null, null, false, [])] };
  read.mockResolvedValue(shown);
  render(<PermissionPreview />);
  fireEvent.click(screen.getByRole("button", { name: "Preview changes" }));
  const chooser = await screen.findByLabelText("Project and account");
  const says = [null, "This account is off. This shows what it may do when it is switched on again.",
    "This project is archived. This shows what the account may do there when the project is restored.",
    "This account is off and this project is archived. This shows what the account may do there when both are back.",
    "No changes for this account in this project.", "There is no enabled account to compare for this entry."];
  says.forEach((words, index) => {
    fireEvent.change(chooser, { target: { value: String(index) } });
    expect(says.filter((one) => one && screen.queryByText(one))).toEqual(words ? [words] : []);
  });
});
